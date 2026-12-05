"""Server-reported deployment samples from completed pinned Ollama attempts."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from statistics import median
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import Observation

OLLAMA_BACKEND = "loopback_ollama_v1"
_SAMPLE_SCHEMA = "potbot.ollama-deployment-sample/1"
_SUMMARY_SCHEMA = "potbot.ollama-deployment-summary/1"
_RESIDENCY_FIELDS = {
    "loaded_model_size_bytes": ("size", 1),
    "loaded_model_vram_bytes": ("size_vram", 0),
    "loaded_context_tokens": ("context_length", 1),
}
_CHAT_FIELDS = {
    "total_duration_ns": ("total_duration", 0),
    "load_duration_ns": ("load_duration", 0),
    "prompt_eval_duration_ns": ("prompt_eval_duration", 0),
    "eval_duration_ns": ("eval_duration", 0),
}
_FIELDS = {**_RESIDENCY_FIELDS, **_CHAT_FIELDS}
_MAX_EXACT_INTEGER = 2**53 - 1


def _known_integer(value: object, minimum: int) -> int | None:
    return value if type(value) is int and minimum <= value <= _MAX_EXACT_INTEGER else None


@dataclass(frozen=True, slots=True)
class OllamaDeploymentSample:
    manifest_revision: str
    loaded_model_size_bytes: int | None
    loaded_model_vram_bytes: int | None
    loaded_context_tokens: int | None
    total_duration_ns: int | None
    load_duration_ns: int | None
    prompt_eval_duration_ns: int | None
    eval_duration_ns: int | None

    def __post_init__(self) -> None:
        metrics = [(getattr(self, field), floor) for field, (_, floor) in _FIELDS.items()]
        if (
            not isinstance(self.manifest_revision, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", self.manifest_revision)
            or all(value is None for value, _ in metrics)
            or any(
                value is not None and _known_integer(value, floor) is None
                for value, floor in metrics
            )
        ):
            raise InvalidInputError("Invalid Ollama deployment measurement")

    def to_dict(self) -> dict[str, Any]:
        return {"schema": _SAMPLE_SCHEMA, **asdict(self)}

    @classmethod
    def from_dict(cls, value: object) -> OllamaDeploymentSample:
        if (
            not isinstance(value, dict)
            or value.keys() != {"schema", *cls.__dataclass_fields__}
            or value["schema"] != _SAMPLE_SCHEMA
        ):
            raise InvalidInputError("Invalid Ollama deployment sample fields")
        return cls(**{field: value[field] for field in cls.__dataclass_fields__})


def capture_ollama_deployment(
    revision: str, completion: dict[str, Any], resident: dict[str, Any]
) -> OllamaDeploymentSample | None:
    """Project optional values from the already checked response and residency row."""
    metrics = {
        field: _known_integer(values.get(provider_field), minimum)
        for values, fields in ((resident, _RESIDENCY_FIELDS), (completion, _CHAT_FIELDS))
        for field, (provider_field, minimum) in fields.items()
    }
    if all(value is None for value in metrics.values()):
        return None
    return OllamaDeploymentSample.from_dict(
        {"schema": _SAMPLE_SCHEMA, "manifest_revision": revision, **metrics}
    )


def validate_ollama_deployment_binding(row: Observation) -> None:
    sample = row.ollama_deployment
    if sample is not None and (
        not isinstance(sample, OllamaDeploymentSample)
        or row.backend != OLLAMA_BACKEND
        or row.status != "completed"
        or row.model_identity != "matched"
        or row.generation_origin not in {"ollama-native-v1-stop", "ollama-native-v1-length"}
        or sample.manifest_revision != row.revision
    ):
        raise InvalidInputError("Ollama deployment sample differs from its completed target")


def ollama_deployment_statistics(rows: Iterable[Observation]) -> dict[str, Any] | None:
    samples = [row.ollama_deployment for row in rows if row.ollama_deployment is not None]
    if not samples:
        return None
    metrics = {}
    for field in _FIELDS:
        values = [value for sample in samples if (value := getattr(sample, field)) is not None]
        metrics[field] = {
            "reported": len(values),
            "median": median(values) if values else None,
            "maximum_observed": max(values) if values else None,
        }
    return {"retained_samples": len(samples), "metrics": metrics}


def summarise_ollama_deployment(rows: Iterable[Observation]) -> dict[str, Any] | None:
    """Keep revisions, roles, splits and prompt variants in separate cohorts."""
    groups: dict[tuple[str, str, str, str, str], list[Observation]] = defaultdict(list)
    for row in rows:
        if row.backend == OLLAMA_BACKEND:
            groups[(row.model_id, row.revision, row.role, row.split, row.variant)].append(row)
    cohorts = [
        {
            "model_id": model,
            "revision": revision,
            "role": role,
            "split": split,
            "variant": variant,
            "retained_attempts": len(attempts),
            "statistics": ollama_deployment_statistics(attempts),
        }
        for (model, revision, role, split, variant), attempts in sorted(groups.items())
    ]
    if not any(cohort["statistics"] is not None for cohort in cohorts):
        return None
    return {"schema": _SUMMARY_SCHEMA, "source": "ollama_api", "cohorts": cohorts}
