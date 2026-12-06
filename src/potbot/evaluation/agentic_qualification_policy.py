"""Predeclared qualification limits carried by a signed holdout release."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from potbot.controller.atomic_tasks import ATOMIC_KINDS
from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_gold_authentication import _hash
from potbot.evaluation.agentic_ollama_process import validate_process_memory_targets

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import ModelTarget

from potbot.evaluation.agentic_qwen import (
    QWEN_ATOMIC_VARIANT,
    QWEN_WORKFLOW_REVIEW_ARMS,
    QWEN_WORKFLOW_REVIEW_PREPARED,
)
from potbot.evaluation.checked_synthesis_bench import (
    QWEN_PREPARATION_PAIR,
    QWEN_WORKFLOW_PREPARED,
    SIGNED_FACT_CONTROLS,
)
from potbot.evaluation.paired_confidence import EXACT_DISCORDANCE_95, HOEFFDING_95

POLICY_KEY = "deployment_qualification_policy"
POLICY_SCHEMA = "potbot.deployment-qualification-policy/1"
_VARIANTS = {"generic", "family", "model_role", QWEN_ATOMIC_VARIANT}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidInputError(message)


def fields(value: object, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != expected:
        raise InvalidInputError(f"Invalid {label} fields")
    return value


def integer(value: object, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def qualification_policy(raw: object) -> dict[str, Any]:
    policy = fields(raw, {"schema", "specialist", "reviewer", "device"}, "qualification policy")
    specialist_value = policy["specialist"]
    explicit_confidence = isinstance(specialist_value, dict) and (
        "paired_confidence_method" in specialist_value
    )
    specialist = fields(
        specialist_value,
        {
            "baseline",
            "candidate",
            "atomic_kind",
            "role",
            "variant",
            "minimum_cases",
            "minimum_accuracy_lower_95_bps",
            "maximum_accuracy_drop_bps",
        }
        | ({"paired_confidence_method"} if explicit_confidence else set()),
        "specialist qualification",
    )
    prepared = specialist["variant"] == QWEN_WORKFLOW_PREPARED
    reviewer = fields(
        policy["reviewer"],
        {
            "targets_sha256",
            "variant",
            "repeat",
            "shuffle_seed",
            "execution_order",
            "minimum_pairs",
            "minimum_accuracy_lower_95_bps",
            "maximum_wrong_approvals_bps",
        }
        | ({"pair_source"} if prepared else set()),
        "reviewer qualification",
    )
    device = fields(
        policy["device"],
        {
            "scope_sha256",
            "runtime_sha256",
            "observer_signer_sha256",
            "maximum_ram_bytes",
            "maximum_vram_bytes",
        },
        "device qualification",
    )
    require(
        policy["schema"] == POLICY_SCHEMA
        and all(
            isinstance(specialist[key], str) and specialist[key]
            for key in ("baseline", "candidate", "atomic_kind", "role", "variant")
        )
        and specialist["baseline"] != specialist["candidate"]
        and specialist["atomic_kind"] in {kind.name for kind in ATOMIC_KINDS}
        and specialist["variant"] in _VARIANTS.union(QWEN_PREPARATION_PAIR)
        and (
            specialist["variant"] not in QWEN_PREPARATION_PAIR
            or (specialist["role"], specialist["atomic_kind"])
            == ("synthesis", "verify_workflow_output")
        )
        and integer(specialist["minimum_cases"], 12, 100)
        and integer(specialist["minimum_accuracy_lower_95_bps"], 1, 10000)
        and integer(specialist["maximum_accuracy_drop_bps"], 0, 10000)
        and specialist.get("paired_confidence_method", HOEFFDING_95)
        in (HOEFFDING_95, EXACT_DISCORDANCE_95),
        "Invalid specialist qualification limits",
    )
    require(
        isinstance(reviewer["variant"], str)
        and reviewer["variant"] in _VARIANTS.union(QWEN_WORKFLOW_REVIEW_ARMS)
        and (
            (specialist["variant"] in QWEN_PREPARATION_PAIR)
            == (reviewer["variant"] in QWEN_WORKFLOW_REVIEW_ARMS)
        )
        and (reviewer["variant"] != QWEN_WORKFLOW_REVIEW_PREPARED or prepared)
        and (not prepared or reviewer["pair_source"] == SIGNED_FACT_CONTROLS)
        and isinstance(reviewer["execution_order"], str)
        and reviewer["execution_order"] in {"shuffled", "model_blocks_v1"}
        and integer(reviewer["repeat"], 1, 5)
        and integer(reviewer["shuffle_seed"], 0, 2**32 - 1)
        and integer(reviewer["minimum_pairs"], 12, 100)
        and integer(reviewer["minimum_accuracy_lower_95_bps"], 1, 10000)
        and integer(reviewer["maximum_wrong_approvals_bps"], 0, 10000),
        "Invalid reviewer qualification limits",
    )
    _hash(reviewer["targets_sha256"], "reviewer target configuration")
    _hash(device["scope_sha256"], "device scope")
    _hash(device["runtime_sha256"], "device runtime")
    _hash(device["observer_signer_sha256"], "device observer pin")
    require(
        integer(device["maximum_ram_bytes"], 1, 2**53 - 1)
        and integer(device["maximum_vram_bytes"], 0, 2**53 - 1),
        "Invalid device peak limits",
    )
    return policy


def release_qualification_policy(
    raw: object, models: list[ModelTarget], variants: tuple[str, ...], trust: dict[str, Any]
) -> dict[str, Any]:
    """Check that the existing release signs the intended comparison and independent observer."""
    policy = qualification_policy(raw)
    specialist = policy["specialist"]
    by_id = {model.id: model for model in models}
    validate_process_memory_targets(models)
    require(
        len(models) == 2
        and set(by_id) == {specialist["baseline"], specialist["candidate"]}
        and all(specialist["role"] in model.roles for model in models)
        and by_id[specialist["candidate"]].backend == "loopback_ollama_v1"
        and by_id[specialist["baseline"]].revision != by_id[specialist["candidate"]].revision
        and variants == (specialist["variant"],),
        "Qualification policy differs from the frozen specialist comparison",
    )
    require(
        policy["device"]["observer_signer_sha256"]
        not in {trust["author"]["signer_sha256"], trust["reviewer"]["signer_sha256"]},
        "Device observer needs a pin distinct from the gold signers",
    )
    return policy
