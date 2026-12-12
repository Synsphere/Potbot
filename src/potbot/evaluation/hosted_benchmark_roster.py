"""Freeze explicit, policy-admitted hosted catalogue choices into benchmark targets."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import _ROLES, ModelTarget
from potbot.models.compatible_services import is_compatible_provider
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers import ProviderSelection

REVISION_PREFIX = "hosted-policy-v1:"


def verify_benchmark_roster_policy(
    models: Sequence[ModelTarget], policy: HostedPolicy | None
) -> None:
    for model in models:
        if (
            model.backend == "hosted"
            and model.revision.startswith(REVISION_PREFIX)
            and (policy is None or model.revision != REVISION_PREFIX + policy.fingerprint)
        ):
            raise InvalidInputError(
                "Exported benchmark roster does not match the execution policy."
            )


def benchmark_roster(
    document: object, selections: list[str], policy: HostedPolicy
) -> dict[str, Any]:
    if (
        not 1 <= len(selections) <= 16
        or len(set(selections)) != len(selections)
        or not isinstance(document, dict)
        or document.get("schema_version") != 1
        or document.get("error", False) is not None
        or not isinstance(document.get("data"), dict)
        or document["data"].get("policy_fingerprint") != policy.fingerprint
        or not isinstance(document["data"].get("models"), list)
        or len(document["data"]["models"]) > 20_000
        or not policy.allow_prompt_disclosure
    ):
        raise InvalidInputError(
            "Benchmark export requires a scoped catalogue, policy and explicit models."
        )
    selected = set(selections)
    models: dict[str, dict[str, Any]] = {}
    for row in document["data"]["models"]:
        if not isinstance(row, dict):
            raise InvalidInputError("Invalid hosted catalogue entry.")
        provider, model = row.get("provider"), row.get("model")
        if not isinstance(provider, str) or not isinstance(model, str):
            raise InvalidInputError("Invalid hosted catalogue identity.")
        identifier = f"{provider}/{model}"
        if identifier not in selected:
            continue
        if (
            identifier in models
            or row.get("source") != "provider_catalog"
            or row.get("generation_enabled") is not True
            or row.get("text_generation", False) is False
        ):
            raise InvalidInputError(
                "A benchmark selection is unavailable, ambiguous or not discovered."
            )
        rule = policy.rule(provider, model)
        if is_compatible_provider(provider):
            policy.compatible_service(provider)
        identity = ProviderSelection(provider, model, rule.protocol)
        if row.get("protocol") != identity.protocol or not (
            rule.input_microunits_per_million or rule.output_microunits_per_million
        ):
            raise InvalidInputError(
                "Benchmark selections need matching protocols and nonzero rate rules."
            )
        roles = sorted(
            role for role in _ROLES if ("coding" if role == "coding" else "reasoning") in rule.roles
        )
        if policy.max_output_tokens < 16:
            raise InvalidInputError("Model policy output limit is below the benchmark minimum.")
        target = {
            "id": identifier
            if len(identifier) <= 80
            else f"{provider}/{content_hash(identifier)[:24]}",
            "model": model,
            "provider": provider,
            "backend": "hosted",
            "roles": roles,
            "revision": REVISION_PREFIX + policy.fingerprint,
            "max_output_tokens": min(384, policy.max_output_tokens),
        }
        ModelTarget.from_dict(target)
        models[identifier] = target
    if models.keys() != selected or len({row["id"] for row in models.values()}) != len(selected):
        raise InvalidInputError(
            "Each benchmark selection must resolve to one distinct discovered model."
        )
    return {"schema_version": 1, "models": [models[identifier] for identifier in selections]}
