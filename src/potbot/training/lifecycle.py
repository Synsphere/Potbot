"""Validate explicit local inputs and publish verifiable training artifacts."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any


def _constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON constant: {value}")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _json(raw: str | bytes) -> Any:
    return json.loads(raw, object_pairs_hook=_object, parse_constant=_constant)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Recipe:
    base: str
    dataset: str
    output: str
    validation_dataset: str | None = None
    method: str = "lora"
    device: str = "cuda"
    export: str = "adapter"
    precision: str = "fp32"
    max_working_bytes: int | None = None
    steps: int = 100
    max_length: int = 1024
    learning_rate: float = 0.0002
    rank: int = 8
    alpha: int = 16
    dropout: float = 0.05
    micro_batch: int = 1
    accumulation: int = 8
    seed: int = 42
    target_modules: tuple[str, ...] = ("q_proj", "v_proj")


@dataclass(frozen=True)
class Job:
    recipe: Recipe
    rows: tuple[tuple[str, str], ...]
    dataset_sha256: str
    validation_rows: tuple[tuple[str, str], ...]
    validation_sha256: str | None
    base_config_sha256: str
    base_weights: tuple[tuple[str, int], ...]

    def provenance(self) -> dict[str, Any]:
        settings = asdict(self.recipe)
        settings["target_modules"] = list(self.recipe.target_modules)
        return {
            "format_version": 1,
            "recipe": settings,
            "dataset_sha256": self.dataset_sha256,
            "dataset_rows": len(self.rows),
            "validation_sha256": self.validation_sha256,
            "validation_rows": len(self.validation_rows),
            "base_config_sha256": self.base_config_sha256,
            "base_weight_inventory": [list(entry) for entry in self.base_weights],
        }


def _enum(value: Any, name: str, choices: tuple[str, ...]) -> None:
    if value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}")


def prepare(path: Path) -> Job:
    path = path.resolve(strict=True)
    values = _json(path.read_text(encoding="utf-8"))
    names = {field.name for field in fields(Recipe)}
    if (
        not isinstance(values, dict)
        or (values.keys() - names)
        or not ({"base", "dataset", "output"} <= values.keys())
    ):
        raise ValueError(
            "Recipe must contain base, dataset and output, and only recognized settings"
        )
    for key in ("base", "dataset", "output", "validation_dataset"):
        if key == "validation_dataset" and values.get(key) is None:
            continue
        value = values[key]
        if not isinstance(value, str) or not value.strip() or "://" in value:
            raise ValueError(f"{key} must be an explicit local path")
        values[key] = str((path.parent / value).resolve())
    if "target_modules" in values:
        modules = values["target_modules"]
        if (
            not isinstance(modules, list)
            or not modules
            or any(not isinstance(item, str) or not item.strip() for item in modules)
        ):
            raise ValueError("target_modules must be a nonempty list of module names")
        values["target_modules"] = tuple(modules)
    recipe = Recipe(**values)
    _enum(recipe.method, "method", ("lora", "qlora", "full"))
    _enum(recipe.device, "device", ("cuda", "cpu"))
    _enum(recipe.export, "export", ("adapter", "adapter-and-merged", "checkpoint"))
    _enum(recipe.precision, "precision", ("fp32", "fp16", "bf16"))
    if (recipe.method == "full") != (recipe.export == "checkpoint"):
        raise ValueError("Full-parameter training requires export=checkpoint, and vice versa")
    if recipe.method == "full":
        budget = recipe.max_working_bytes
        if type(budget) is not int or budget < 1:
            raise ValueError(
                "Full-parameter training requires an explicit positive max_working_bytes"
            )
    elif recipe.max_working_bytes is not None:
        raise ValueError(
            "max_working_bytes is currently supported only for full-parameter training"
        )
    if recipe.device == "cpu" and recipe.precision != "fp32":
        raise ValueError("CPU mode requires fp32")
    if recipe.method == "qlora" and (
        recipe.device != "cuda" or recipe.export != "adapter" or recipe.precision == "fp32"
    ):
        raise ValueError("QLoRA requires CUDA, fp16/bf16 and adapter-only export")
    for key in ("steps", "max_length", "rank", "alpha", "micro_batch", "accumulation", "seed"):
        value = getattr(recipe, key)
        minimum = 0 if key == "seed" else 2 if key == "max_length" else 1
        if type(value) is not int or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
    for key, low, high in (("learning_rate", 0, 1), ("dropout", -1, 1)):
        value = getattr(recipe, key)
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or not low < value < high
            or value < 0
        ):
            raise ValueError(f"Invalid {key}")
    base, dataset, output = map(Path, (recipe.base, recipe.dataset, recipe.output))
    if not base.is_dir():
        raise ValueError("base must be a local Hugging Face checkpoint directory (not GGUF)")
    config_path = base / "config.json"
    config = _json(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not config.get("model_type") or config.get("auto_map"):
        raise ValueError("Base must use a built-in Transformers architecture without custom code")
    if config.get("quantization_config"):
        raise ValueError("Supply an unquantized base; QLoRA applies 4-bit loading itself")
    weights = tuple(
        (file.name, file.stat().st_size)
        for file in sorted(base.glob("model*.safetensors"))
        if file.is_file() and file.stat().st_size > 0
    )
    if not weights:
        raise ValueError("Base must have nonempty model*.safetensors weights")
    index = base / "model.safetensors.index.json"
    if index.exists():
        entries = _json(index.read_text(encoding="utf-8"))
        names = {name for name, _ in weights}
        if not isinstance(entries, dict) or not isinstance(entries.get("weight_map"), dict):
            raise ValueError("Invalid sharded weight index")
        if not entries["weight_map"] or any(
            not isinstance(value, str) or value not in names
            for value in entries["weight_map"].values()
        ):
            raise ValueError("Model shard index references absent or nonlocal weights")
    elif not (base / "model.safetensors").is_file():
        raise ValueError("Missing model.safetensors or model.safetensors.index.json")
    if not output.parent.is_dir() or output.exists() or output.is_relative_to(base):
        raise ValueError("output must be a new directory outside base with an existing parent")
    rows, dataset_hash = _read_rows(dataset)
    validation_rows: tuple[tuple[str, str], ...] = ()
    validation_hash = None
    if recipe.validation_dataset is not None:
        validation_rows, validation_hash = _read_rows(Path(recipe.validation_dataset))
        train_prompts = {_prompt_identity(prompt) for prompt, _ in rows}
        if train_prompts & {_prompt_identity(prompt) for prompt, _ in validation_rows}:
            raise ValueError("Validation prompts overlap the training dataset")
    return Job(
        recipe, rows, dataset_hash, validation_rows, validation_hash, digest(config_path), weights
    )


def _prompt_identity(prompt: str) -> str:
    return " ".join(prompt.casefold().split())


def _read_rows(dataset: Path) -> tuple[tuple[tuple[str, str], ...], str]:
    if not dataset.is_file():
        raise ValueError("dataset must be a local UTF-8 JSONL file")
    raw = dataset.read_bytes()
    rows: list[tuple[str, str]] = []
    for line_number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = _json(line)
        except ValueError as exc:
            raise ValueError(f"Invalid dataset JSON at line {line_number}: {exc}") from exc
        if (
            not isinstance(row, dict)
            or row.keys() != {"prompt", "completion"}
            or any(not isinstance(value, str) or not value.strip() for value in row.values())
        ):
            raise ValueError(
                f"Expected nonempty prompt and completion at dataset line {line_number}"
            )
        rows.append((row["prompt"], row["completion"]))
    if not rows:
        raise ValueError("dataset contains no training rows")
    return tuple(rows), hashlib.sha256(raw).hexdigest()


def _inventory(root: Path) -> dict[str, str]:
    inventory = {}
    for name in ("adapter", "merged", "checkpoint"):
        tree = root / name
        if tree.exists():
            for path in sorted(tree.rglob("*")):
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise ValueError("Artifact may not contain linked files")
                if path.is_file():
                    inventory[path.relative_to(root).as_posix()] = digest(path)
    for name in ("training-log.jsonl", "training-plan.json"):
        path = root / name
        if path.is_file():
            if path.is_symlink():
                raise ValueError("Artifact may not contain linked files")
            inventory[name] = digest(path)
    return inventory


def _validate_checkpoint(root: Path, files: dict[str, str], name: str) -> None:
    if f"{name}/config.json" not in files or not any(
        key.startswith(f"{name}/model")
        and key.endswith(".safetensors")
        and (root / key).stat().st_size > 0
        for key in files
    ):
        raise ValueError(f"Runner did not produce a full safetensors checkpoint in {name}")


def _validate_artifact(root: Path, files: dict[str, str], export: str) -> None:
    if export == "checkpoint":
        _validate_checkpoint(root, files, "checkpoint")
        return
    mandatory = {"adapter/adapter_config.json", "adapter/adapter_model.safetensors"}
    if not mandatory <= files.keys():
        raise ValueError("Runner did not produce a standard PEFT adapter")
    config = _json((root / "adapter" / "adapter_config.json").read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("peft_type") != "LORA":
        raise ValueError("Adapter config does not identify a PEFT LoRA adapter")
    if not (root / "adapter" / "adapter_model.safetensors").stat().st_size:
        raise ValueError("Adapter weights are empty")
    if export == "adapter-and-merged":
        _validate_checkpoint(root, files, "merged")


def run(job: Job) -> dict[str, Any]:
    from .runner import train

    root = Path(job.recipe.output)
    root.mkdir()  # Exclusive: never replace or resume into a populated directory.
    (root / "INCOMPLETE").touch(exist_ok=False)
    with (root / "training-plan.json").open("x", encoding="utf-8") as stream:
        json.dump(job.provenance(), stream, indent=2)
        stream.write("\n")
    try:
        backend = train(job, root)
    except Exception as exc:
        with (root / "training-log.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": "failed", "error": str(exc)}) + "\n")
        raise
    files = _inventory(root)
    _validate_artifact(root, files, job.recipe.export)
    result = {**job.provenance(), "backend": backend, "sha256_files": files}
    temporary = root / "training-manifest.json.pending"
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    temporary.rename(root / "training-manifest.json")
    (root / "INCOMPLETE").unlink()
    return verify(root)


def verify(root: Path) -> dict[str, Any]:
    root = root.resolve(strict=True)
    if (root / "INCOMPLETE").exists():
        raise ValueError("Training output is incomplete")
    result = _json((root / "training-manifest.json").read_text(encoding="utf-8"))
    if not isinstance(result, dict) or result.get("format_version") != 1:
        raise ValueError("Unsupported training manifest")
    settings = result.get("recipe")
    if not isinstance(settings, dict) or settings.get("export") not in (
        "adapter",
        "adapter-and-merged",
        "checkpoint",
    ):
        raise ValueError("Invalid training-manifest recipe")
    expected = result.get("sha256_files")
    actual = _inventory(root)
    if expected != actual:
        raise ValueError("Training artifact inventory or SHA-256 mismatch")
    _validate_artifact(root, actual, settings["export"])
    return result
