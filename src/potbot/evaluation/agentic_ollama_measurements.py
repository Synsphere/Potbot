"""Server-reported deployment samples from completed pinned Ollama attempts."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from statistics import median
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_ollama_process import OllamaProcessMemory

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import Observation

OLLAMA_BACKEND = "loopback_ollama_v1"
_SAMPLE_SCHEMA = "potbot.ollama-deployment-sample/1"
_PROCESS_SAMPLE_SCHEMA = "potbot.ollama-deployment-sample/2"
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
    process_memory: OllamaProcessMemory | None = None

    def __post_init__(self) -> None:
        metrics = [(getattr(self, field), floor) for field, (_, floor) in _FIELDS.items()]
        if (
            not isinstance(self.manifest_revision, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", self.manifest_revision)
            or (self.process_memory is None and all(value is None for value, _ in metrics))
            or (
                self.process_memory is not None
                and not isinstance(self.process_memory, OllamaProcessMemory)
            )
            or any(
                value is not None and _known_integer(value, floor) is None
                for value, floor in metrics
            )
        ):
            raise InvalidInputError("Invalid Ollama deployment measurement")

    def to_dict(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "schema": _SAMPLE_SCHEMA,
            "manifest_revision": self.manifest_revision,
        }
        fields.update({field: getattr(self, field) for field in _FIELDS})
        if self.process_memory is not None:
            fields["schema"] = _PROCESS_SAMPLE_SCHEMA
            fields["process_memory"] = asdict(self.process_memory)
        return fields

    @classmethod
    def from_dict(cls, value: object) -> OllamaDeploymentSample:
        base_fields = {"schema", "manifest_revision", *_FIELDS}
        if not isinstance(value, dict):
            raise InvalidInputError("Invalid Ollama deployment sample fields")
        schema = value.get("schema")
        process = None
        if schema == _PROCESS_SAMPLE_SCHEMA and value.keys() == base_fields | {"process_memory"}:
            raw = value["process_memory"]
            if (
                not isinstance(raw, dict)
                or raw.keys() != OllamaProcessMemory.__dataclass_fields__.keys()
            ):
                raise InvalidInputError("Invalid Ollama process memory fields")
            process = OllamaProcessMemory(**raw)
        elif schema != _SAMPLE_SCHEMA or value.keys() != base_fields:
            raise InvalidInputError("Invalid Ollama deployment sample fields")
        return cls(
            **{field: value[field] for field in base_fields - {"schema"}},
            process_memory=process,
        )


def capture_ollama_deployment(
    revision: str,
    completion: dict[str, Any],
    resident: dict[str, Any],
    *,
    process_memory: OllamaProcessMemory | None = None,
) -> OllamaDeploymentSample | None:
    """Project optional values from the already checked response and residency row."""
    metrics = {
        field: _known_integer(values.get(provider_field), minimum)
        for values, fields in ((resident, _RESIDENCY_FIELDS), (completion, _CHAT_FIELDS))
        for field, (provider_field, minimum) in fields.items()
    }
    if process_memory is None and all(value is None for value in metrics.values()):
        return None
    payload: dict[str, Any] = {"schema": _SAMPLE_SCHEMA, "manifest_revision": revision, **metrics}
    if process_memory is not None:
        payload.update(schema=_PROCESS_SAMPLE_SCHEMA, process_memory=asdict(process_memory))
    return OllamaDeploymentSample.from_dict(payload)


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
    return deployment_sample_statistics(samples)


def deployment_sample_statistics(samples: list[OllamaDeploymentSample]) -> dict[str, Any] | None:
    """Summarize measured values only, retaining the denominator for each field."""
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
    result: dict[str, Any] = {"retained_samples": len(samples), "metrics": metrics}
    processes: dict[str, list[OllamaProcessMemory]] = defaultdict(list)
    for sample in samples:
        if sample.process_memory is not None:
            processes[sample.process_memory.method].append(sample.process_memory)
    if processes:
        result["process_memory"] = [
            {
                "method": method,
                "reported": len(group),
                "distinct_runners": len({sample.runner_sha256 for sample in group}),
                "maximum_observed_peak_rss_bytes": max(sample.peak_rss_bytes for sample in group),
            }
            for method, group in sorted(processes.items())
        ]
    return result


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
