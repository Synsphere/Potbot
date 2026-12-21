# Offline supervised training

Potbot includes an opt-in operator command for adapting a trusted, **local Hugging Face
causal-language-model checkpoint**. It does not change routing or start training from
the server/UI. It uses a separately provisioned Python environment with trusted PyTorch,
Transformers, PEFT, Accelerate and safetensors. QLoRA additionally needs a compatible
CUDA bitsandbytes build. The command never installs or downloads these dependencies,
model weights, datasets, or custom model code. The same interpreter must have Potbot
installed or the checkout's `src` on `PYTHONPATH`.

Prepare a UTF-8 JSONL file with exactly two text fields per record:

```json
{"prompt":"User: Explain a quaver.\nAssistant:","completion":" A quaver is an eighth note."}
```

Prompt and completion are encoded separately; the prompt and padding are masked from
the training loss. Include the exact role/separator text you want, or format your chats
into prompt/completion pairs using the specific local tokenizer before training. Examples
over the token budget fail rather than silently truncating or dropping the target.

Example `recipe.json` (paths relative to this file):

```json
{
  "base": "./base",
  "dataset": "./train.jsonl",
  "output": "./lora-run-001",
  "method": "lora",
  "device": "cuda",
  "precision": "fp16",
  "export": "adapter",
  "steps": 100,
  "max_length": 1024,
  "learning_rate": 0.0002,
  "rank": 8,
  "alpha": 16,
  "dropout": 0.05,
  "micro_batch": 1,
  "accumulation": 8,
  "target_modules": ["q_proj", "v_proj"],
  "seed": 42
}
```

```text
python -m potbot.training validate recipe.json
python -m potbot.training run recipe.json
python -m potbot.training verify lora-run-001
```

Optionally set `"validation_dataset": "./held-out.jsonl"` for held-out loss.
Training prompts may not reappear in validation (case/whitespace-normalized),
and no quality metric is reported on training data in place of validation.

Validation checks paths, recipe, dataset and checkpoint layout without importing ML
dependencies. Running also checks installed components, device, tokenizer, modules and
model compatibility. CUDA is the default and must expose exactly one GPU; use
`CUDA_VISIBLE_DEVICES` before starting Python to select it on multi-GPU machines. CPU
must be selected explicitly and uses fp32. Ordinary LoRA loads full-precision base
weights, so size the GPU for a full model plus training workspace (training is not an
8 GB guarantee). QLoRA is opt-in (`method: "qlora"`, fp16/bf16, CUDA); it reads a
local, **unquantized** safetensors checkpoint and quantizes on load. It does not train
a GGUF, an existing PEFT adapter, or an already-quantized checkpoint. Unsupported
architectures, tokenizer settings, and unavailable CUDA/4-bit acceleration fail.

A successful new run publishes `adapter/` (PEFT config, LoRA safetensors and tokenizer)
a pre-run `training-plan.json`, durable step metrics in `training-log.jsonl`,
and `training-manifest.json` (dataset SHA-256 and record count, base config SHA-256
and weight names/sizes, effective recipe, package versions, loss, steps, and artifact
SHA-256 values). Base weights are not hashed in full. Partial runs retain an
`INCOMPLETE` marker and cannot pass verify; use a different output directory for
another run. The CLI never replaces an existing output directory. The seed and deterministic training mode are logged; do not expect bit-for-bit
reproducibility across model-library versions, architectures, or devices. A merged
checkpoint is an inference artifact, not optimizer state. Optimizer resume,
distributed training and hosted backends are not supported
by this command.

Use the adapter with the exact same base in a PEFT-capable runtime. If you need a
standalone checkpoint, use `"export": "adapter-and-merged"` with **ordinary LoRA**.
This adds a separate `merged/` Hugging Face checkpoint with safe-merged weights and a
tokenizer; the adapter remains available. Quantized merging is deliberately rejected.
Hugging Face and GGUF are distinct formats: a PEFT adapter is not a GGUF adapter. For
llama.cpp or another GGUF-only runtime, convert the merged directory with your trusted
local architecture-compatible GGUF converter, then validate it in that runtime before
routing traffic. Alternatively use llama.cpp's PEFT-to-LoRA-GGUF conversion if that
specific base/adapter pair is supported by your installed converter, and use it only
with the matching base GGUF. Potbot's training command does not perform conversion
or automatically register or activate any output.


## Full-parameter checkpoint training (explicit opt-in)

Use `"method": "full"` and `"export": "checkpoint"` together. This updates the
original model's trainable weights, not a LoRA adapter, and writes a separate
`checkpoint/` with full safetensors and tokenizer files. It does not modify the
source model. Supply a positive `max_working_bytes` to authorize the working-memory
envelope; the runner compares a conservative checkpoint-size estimate (12 times
base weight size plus 64 MiB) against that budget and the available RAM or VRAM
before loading the model. CPU availability uses locally installed psutil.
This preflight is not an allocation guarantee: sequence lengths and batch
sizes affect activation memory, and training can still run out of memory.
QLoRA, optimizer resume and GGUF input are not available in full mode. The
standalone output is an inference checkpoint, not resumable optimizer state.
