"""Lazy, local-only Transformers + PEFT supervised training backend."""

from __future__ import annotations

import json
import math
import os
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .lifecycle import Job


def _tokenize(tokenizer: Any, prompt: str, completion: str, limit: int) -> dict[str, list[int]]:
    prefix = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    suffix = tokenizer(completion, add_special_tokens=False)["input_ids"]
    bos = tokenizer.bos_token_id
    eos = tokenizer.eos_token_id
    if bos is not None:
        prefix = [bos, *prefix]
    if eos is not None and (not suffix or suffix[-1] != eos):
        suffix = [*suffix, eos]
    if not prefix or not suffix or len(prefix) + len(suffix) > limit:
        raise ValueError("Encoded row has no context/target tokens or exceeds max_length")
    return {"input_ids": prefix + suffix, "labels": [-100] * len(prefix) + suffix}


def train(job: Job, root: Path) -> dict[str, Any]:
    # Set these before importing any model packages.
    os.environ.update(
        {
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "WANDB_MODE": "disabled",
        }
    )
    try:
        accelerate = import_module("accelerate")
        peft = import_module("peft")
        torch = import_module("torch")
        transformers = import_module("transformers")
        safe_open = import_module("safetensors").safe_open
    except ImportError as exc:
        raise ImportError(
            "Install trusted torch, Transformers, Accelerate, PEFT and safetensors "
            "in an isolated training environment before running an offline recipe"
        ) from exc

    recipe = job.recipe
    cuda = recipe.device == "cuda"
    if int(os.environ.get("WORLD_SIZE", "1")) != 1:
        raise ValueError("Multi-process training is not supported")
    if cuda and (not torch.cuda.is_available() or torch.cuda.device_count() != 1):
        raise ValueError("Expose exactly one usable CUDA GPU; no CPU fallback is performed")
    if cuda and recipe.precision == "bf16" and not torch.cuda.is_bf16_supported():
        raise ValueError("This CUDA device does not support bf16")
    quantized = recipe.method == "qlora"
    bitsandbytes_version = None
    if quantized:
        try:
            bitsandbytes_version = import_module("bitsandbytes").__version__
        except ImportError as exc:
            raise ImportError("QLoRA requires locally installed CUDA-capable bitsandbytes") from exc
    full = recipe.method == "full"
    estimate = None
    if full:
        # Conservative checkpoint-size allowance for fp32 weights, gradients, optimizer
        # state and overhead. Activations/allocator overhead vary by sequence and model;
        # this is a preflight, not a guarantee against OOM.
        estimate = 12 * sum(size for _, size in job.base_weights) + 64 * 1024**2
        budget = recipe.max_working_bytes
        if budget is None or estimate > budget:
            raise ValueError(
                f"Full-parameter memory estimate {estimate} B exceeds operator budget {budget} B"
            )
        available = (
            torch.cuda.mem_get_info()[0]
            if cuda
            else import_module("psutil").virtual_memory().available
        )
        if estimate > available:
            raise ValueError(
                f"Full-parameter memory estimate {estimate} B exceeds available memory {available} B"
            )
    transformers.enable_full_determinism(recipe.seed)
    offline = {"local_files_only": True, "trust_remote_code": False}
    tokenizer = transformers.AutoTokenizer.from_pretrained(recipe.base, **offline)
    if tokenizer.pad_token_id is None:
        if tokenizer.eos_token is None:
            raise ValueError("Tokenizer needs a padding or EOS token")
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    def encode(rows: tuple[tuple[str, str], ...], label: str) -> list[dict[str, list[int]]]:
        examples = []
        for index, (prompt, completion) in enumerate(rows, 1):
            try:
                examples.append(_tokenize(tokenizer, prompt, completion, recipe.max_length))
            except ValueError as exc:
                raise ValueError(f"{label} record {index}: {exc}") from exc
        return examples

    examples = encode(job.rows, "Training dataset")
    held_out = encode(job.validation_rows, "Validation dataset")

    def log(record: dict[str, Any]) -> None:
        with (root / "training-log.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, allow_nan=False) + "\n")

    callback_class: Any = transformers.TrainerCallback

    class DurableLog(callback_class):  # type: ignore[misc]
        def on_log(self, args: Any, state: Any, control: Any, **kwargs: Any) -> None:
            logs = kwargs.get("logs") or {}
            # Non-finite quality metrics are rejected separately; keep logs valid JSON.
            metrics = {
                name: value
                for name, value in logs.items()
                if isinstance(value, (int, float)) and math.isfinite(value)
            }
            log({"event": "metrics", "step": state.global_step, "metrics": metrics})

    def collate(records: list[dict[str, list[int]]]) -> dict[str, Any]:
        size = max(len(record["input_ids"]) for record in records)
        ids, masks, labels = [], [], []
        for record in records:
            count = len(record["input_ids"])
            pad = size - count
            ids.append(record["input_ids"] + [tokenizer.pad_token_id] * pad)
            masks.append([1] * count + [0] * pad)
            labels.append(record["labels"] + [-100] * pad)
        return {
            "input_ids": torch.tensor(ids, dtype=torch.long),
            "attention_mask": torch.tensor(masks, dtype=torch.long),
            "labels": torch.tensor(labels, dtype=torch.long),
        }

    options: dict[str, Any] = {**offline, "use_safetensors": True}
    if quantized:
        compute = torch.bfloat16 if recipe.precision == "bf16" else torch.float16
        options.update(
            {
                "device_map": {"": 0},
                "quantization_config": transformers.BitsAndBytesConfig(
                    load_in_4bit=True,
                    bnb_4bit_quant_type="nf4",
                    bnb_4bit_use_double_quant=True,
                    bnb_4bit_compute_dtype=compute,
                ),
            }
        )
    else:
        options["torch_dtype"] = torch.float32
    model = transformers.AutoModelForCausalLM.from_pretrained(recipe.base, **options)
    if getattr(model.config, "is_encoder_decoder", False):
        raise ValueError("Only decoder-only causal language models are supported")
    if quantized:
        if not getattr(model, "is_loaded_in_4bit", False):
            raise ValueError("Requested QLoRA but the base was not loaded in 4-bit mode")
        model = peft.prepare_model_for_kbit_training(model, use_gradient_checkpointing=False)
    if not full:
        model = peft.get_peft_model(
            model,
            peft.LoraConfig(
                task_type=peft.TaskType.CAUSAL_LM,
                r=recipe.rank,
                lora_alpha=recipe.alpha,
                lora_dropout=recipe.dropout,
                target_modules=list(recipe.target_modules),
                bias="none",
            ),
        )
    trainable = sum(tensor.numel() for tensor in model.parameters() if tensor.requires_grad)
    if trainable == 0:
        raise ValueError("No model parameters are trainable")
    args = transformers.TrainingArguments(
        output_dir=str(root / "trainer"),
        use_cpu=not cuda,
        max_steps=recipe.steps,
        learning_rate=recipe.learning_rate,
        per_device_train_batch_size=recipe.micro_batch,
        gradient_accumulation_steps=recipe.accumulation,
        fp16=recipe.precision == "fp16",
        bf16=recipe.precision == "bf16",
        seed=recipe.seed,
        data_seed=recipe.seed,
        optim="adamw_torch",
        save_strategy="no",
        report_to=[],
        disable_tqdm=True,
        full_determinism=True,
        logging_strategy="steps",
        logging_steps=1,
        dataloader_num_workers=0,
    )
    if args.device.type != recipe.device:
        raise ValueError(f"Requested {recipe.device} but Trainer selected {args.device.type}")
    trainer = transformers.Trainer(
        model=model,
        args=args,
        train_dataset=examples,
        data_collator=collate,
        eval_dataset=held_out or None,
        callbacks=[DurableLog()],
    )
    log({"event": "started", "requested_steps": recipe.steps, "device": str(args.device)})
    result = trainer.train()
    if result.global_step != recipe.steps or not math.isfinite(result.training_loss):
        raise ValueError("Training did not complete the requested steps with finite loss")
    validation_loss = None
    if held_out:
        validation_loss = trainer.evaluate().get("eval_loss")
        if validation_loss is None or not math.isfinite(validation_loss):
            raise ValueError("Held-out evaluation did not produce finite validation loss")
    if full:
        checkpoint = root / "checkpoint"
        model.save_pretrained(checkpoint, safe_serialization=True)
        tokenizer.save_pretrained(checkpoint)
        for shard in checkpoint.glob("model*.safetensors"):
            with safe_open(shard, framework="pt", device="cpu") as weights:
                if not weights.keys():
                    raise ValueError("Exported checkpoint shard has no readable tensors")
    else:
        adapter = root / "adapter"
        model.save_pretrained(adapter, safe_serialization=True)
        tokenizer.save_pretrained(adapter)
        with safe_open(
            adapter / "adapter_model.safetensors", framework="pt", device="cpu"
        ) as weights:
            if not any("lora_" in name for name in weights.keys()):
                raise ValueError("Export did not contain any readable LoRA tensors")
        if recipe.export == "adapter-and-merged":
            merged = root / "merged"
            model.config.use_cache = True
            model.merge_and_unload(safe_merge=True).save_pretrained(merged, safe_serialization=True)
            tokenizer.save_pretrained(merged)
    log({"event": "exported", "export": recipe.export})
    return {
        "method": recipe.method,
        "estimated_working_bytes": estimate,
        "device": str(args.device),
        "trainable_parameters": trainable,
        "global_step": result.global_step,
        "training_loss": result.training_loss,
        "validation_loss": validation_loss,
        "torch": str(torch.__version__),
        "transformers": transformers.__version__,
        "peft": peft.__version__,
        "accelerate": accelerate.__version__,
        "bitsandbytes": bitsandbytes_version,
    }
