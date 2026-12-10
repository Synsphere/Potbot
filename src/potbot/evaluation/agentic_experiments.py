"""Freeze an atomic experiment and reconcile every predeclared primary cell.

Pure retained-evidence analysis; no inference, replay, resource attestation or
routing authority. A content hash proves consistency, not historical priority.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from potbot.controller.atomic_tasks import ATOMIC_KINDS
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_atomic_bench import validated_atomic_observations
from potbot.evaluation.agentic_dataset import atomic_input_identity
from potbot.evaluation.agentic_model_bench import ModelTarget, RoleSuite, prompt_for_case
from potbot.evaluation.agentic_ollama_measurements import summarise_ollama_deployment
from potbot.evaluation.agentic_ollama_process import (
    PROCESS_PROFILE_KEY,
    process_memory_profile,
    validate_process_memory_targets,
)
from potbot.evaluation.agentic_qualification_policy import POLICY_KEY
from potbot.evaluation.agentic_qwen import QWEN_ATOMIC_VARIANT
from potbot.evaluation.checked_synthesis_bench import (
    BENCHMARK_VARIANTS,
    CHECKED_TRANSPORT,
    QWEN_NATIVE_WORKFLOW_ARMS,
    QWEN_PREPARATION_PAIR,
    BenchmarkVariant,
    check_matrix,
    paired_results,
    response_schema,
)
from potbot.evaluation.research_context_bench import RESEARCH_ARMS

_EVIDENCE = {
    "candidate_package",
    "gold_review",
    "dataset_card",
    "deployment_bindings",
    "review_bundle",
}
_OPTIONAL_EVIDENCE = {
    "shadow_policy",
    "gold_trust",
    "gold_authentication",
    "holdout_development_suite",
    "holdout_release",
    POLICY_KEY,
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidInputError(message)


def read_experiment_document(path: Path) -> Any:
    """Read bounded retained metadata, including finite statistical fractions.

    Model response envelopes intentionally forbid floats and have a smaller node
    limit. Experiment reports are a separate nonexecuting file contract.
    """
    with path.open("rb") as stream:
        raw = stream.read(16 * 1024 * 1024 + 1)
    _require(len(raw) <= 16 * 1024 * 1024, "Experiment document exceeds 16 MiB")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            _require(key not in result, "Duplicate experiment JSON key")
            result[key] = value
        return result

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeError, RecursionError):
        raise InvalidInputError("Invalid experiment JSON") from None
    stack = [(value, 1)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        _require(depth <= 32 and nodes <= 200000, "Experiment JSON exceeds structural bounds")
        if isinstance(item, dict):
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
    canonical_json(value)  # Reject NaN, Infinity and exponent overflow anywhere.
    return value


def freeze_atomic_experiment(
    suite: RoleSuite,
    models: list[ModelTarget],
    *,
    variants: tuple[BenchmarkVariant, ...],
    repeat: int,
    shuffle_seed: int,
    evidence: dict[str, Any],
    execution_order: str = "shuffled",
    measure_process_memory: bool = False,
) -> dict[str, Any]:
    """Bind exact inputs, targets, prompt bytes, evidence and bounded cell order."""
    _require(
        execution_order in {"shuffled", "model_blocks_v1"}
        and type(measure_process_memory) is bool
        and type(repeat) is int
        and 1 <= repeat <= 5
        and type(shuffle_seed) is int
        and 0 <= shuffle_seed < 2**32
        and bool(variants)
        and len(set(variants)) == len(variants)
        and not set(variants) - set(BENCHMARK_VARIANTS)
        and 1 <= len(models) <= 16
        and len({model.id for model in models}) == len(models)
        and type(suite.schema_version) is int
        and suite.schema_version == 1,
        "Invalid frozen experiment bounds",
    )
    _require(
        isinstance(evidence, dict) and _EVIDENCE <= set(evidence) <= _EVIDENCE | _OPTIONAL_EVIDENCE,
        "Experiment evidence must declare every supported binding",
    )
    if measure_process_memory:
        validate_process_memory_targets(models)
    if evidence.get("shadow_policy") is not None:
        from potbot.evaluation.agentic_shadow import validate_shadow_policy

        validate_shadow_policy(evidence["shadow_policy"], suite, models, variants)
    from potbot.evaluation.agentic_gold_authentication import authenticated_experiment_review

    gold = authenticated_experiment_review(suite, evidence)
    if gold is not None:
        _require(
            gold["authentication"]["agreement_authenticated"],
            "Authenticated gold is incomplete or conflicting",
        )
    from potbot.evaluation.agentic_holdout import authenticate_holdout_release

    holdout = authenticate_holdout_release(
        suite,
        models,
        variants=variants,
        repeat=repeat,
        shuffle_seed=shuffle_seed,
        execution_order=execution_order,
        evidence=evidence,
        gold=gold,
    )
    if evidence.get(POLICY_KEY) is not None:
        _require(
            holdout is not None and measure_process_memory,
            "Deployment qualification needs a signed holdout and process observation",
        )
    from potbot.evaluation.agentic_reviewers import (
        PROTECTED_REVIEW_KEY,
        admit_reviewer_models,
        reviewer_suite,
    )

    review = evidence.get("review_bundle")
    protected_review = None
    if isinstance(review, dict) and PROTECTED_REVIEW_KEY in review:
        frozen_review, _, subjects = reviewer_suite(review)
        _require(
            holdout is None
            and suite == frozen_review
            and measure_process_memory
            and len(models) == 1
            and models[0].backend == "loopback_ollama_v1"
            and models[0].roles == ("judge",),
            "Protected review requires its exact measured local reviewer matrix",
        )
        admit_reviewer_models(models, subjects)
        protected_review = review[PROTECTED_REVIEW_KEY]

    checked = check_matrix(suite, models, variants)
    kinds = {kind.name for kind in ATOMIC_KINDS}
    seen: set[str] = set()
    count = 0
    used: set[str] = set()
    for case in suite.cases:
        identity = atomic_input_identity(case)
        _require(
            (case.context or {}).get("atomic_kind") in kinds and identity not in seen,
            "Experiment needs known atomic kinds and distinct task inputs",
        )
        seen.add(identity)
        eligible = [model for model in models if case.role in model.roles]
        _require(bool(eligible), "Every frozen case needs an eligible target")
        used.update(model.id for model in eligible)
        count += len(eligible) * len(variants) * repeat
    _require(
        used == {model.id for model in models} and count <= 1600,
        "Experiment contains an unused target or exceeds 1600 cells",
    )
    cells = [
        {
            "case_id": case.id,
            "model_id": model.id,
            "variant": variant,
            "trial": trial,
            "input_sha256": case.input_digest,
            "prompt_sha256": prompt_for_case(model.model, case, variant).identity,
        }
        for case in suite.cases
        for model in models
        if case.role in model.roles
        for variant in variants
        for trial in range(1, repeat + 1)
    ]
    payload: dict[str, Any] = {
        "schema": "potbot.atomic-experiment-plan/1",
        "suite_sha256": suite.identity,
        "targets_sha256": content_hash([asdict(model) for model in models]),
        "variants": list(variants),
        "repeat": repeat,
        "shuffle_seed": shuffle_seed,
        "evidence_sha256": {
            key: content_hash(evidence[key]) if evidence[key] is not None else None
            for key in sorted(
                _EVIDENCE | {key for key in _OPTIONAL_EVIDENCE if evidence.get(key) is not None}
            )
        },
        "cells": cells,
    }
    if holdout is not None:
        payload["protected_holdout"] = holdout
    if protected_review is not None:
        payload[PROTECTED_REVIEW_KEY] = protected_review
    if measure_process_memory:
        payload[PROCESS_PROFILE_KEY] = process_memory_profile()
    if any(model.backend == "loopback_ollama_v1" for model in models):
        from potbot.evaluation.agentic_ollama_transport import matrix_transport_profile

        payload["transport_profiles"] = {"loopback_ollama_v1": matrix_transport_profile(variants)}
    from potbot.evaluation.agentic_openai_profile import profile_for_target

    openai_profiles = {
        model.id: profile for model in models if (profile := profile_for_target(model)) is not None
    }
    if openai_profiles:
        payload.setdefault("transport_profiles", {})["openai_cheap_v1"] = openai_profiles
    if checked:
        key = "research_context" if variants[0] in RESEARCH_ARMS else "checked_synthesis"
        payload[key] = {
            "transport": CHECKED_TRANSPORT,
            "temperature": 0,
            "seed": 42,
            "response_schema_sha256": {
                case.id: content_hash(response_schema(case)) for case in suite.cases
            },
        }
    if set(QWEN_PREPARATION_PAIR) <= set(variants):
        payload["prepared_workflow"] = {
            "arms": list(QWEN_PREPARATION_PAIR),
            "response_schema_sha256": {
                case.id: content_hash(response_schema(case)) for case in suite.cases
            },
        }
    if execution_order != "shuffled":
        payload["execution_order"] = execution_order
    return {**payload, "plan_sha256": content_hash(payload)}


def admit_atomic_experiment(
    document: object,
    suite: RoleSuite,
    models: list[ModelTarget],
    *,
    variants: tuple[BenchmarkVariant, ...],
    repeat: int,
    shuffle_seed: int,
    evidence: dict[str, Any],
    execution_order: str = "shuffled",
) -> dict[str, Any]:
    """Rebuild instead of trusting a rehashed caller-provided cell list."""
    rebuilt = freeze_atomic_experiment(
        suite,
        models,
        variants=variants,
        repeat=repeat,
        shuffle_seed=shuffle_seed,
        evidence=evidence,
        execution_order=execution_order,
        measure_process_memory=isinstance(document, dict) and PROCESS_PROFILE_KEY in document,
    )
    _require(
        isinstance(document, dict) and canonical_json(document) == canonical_json(rebuilt),
        "Experiment differs from its frozen inputs, bindings or execution matrix",
    )
    return rebuilt


def audit_atomic_experiment(
    plan: object,
    document: dict[str, Any],
    suite: RoleSuite,
    models: list[ModelTarget],
    *,
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """Regrade complete retained outputs; keep every missing/uncertain denominator."""
    _require(isinstance(plan, dict), "Invalid experiment plan")
    assert isinstance(plan, dict)
    _require(isinstance(plan.get("variants"), list), "Invalid experiment variants")
    rebuilt = admit_atomic_experiment(
        plan,
        suite,
        models,
        variants=tuple(plan["variants"]),
        repeat=plan.get("repeat", 0),
        shuffle_seed=plan.get("shuffle_seed", -1),
        evidence=evidence,
        execution_order=plan.get("execution_order", "shuffled"),
    )
    from potbot.evaluation.agentic_reviewers import PROTECTED_REVIEW_KEY

    _require(
        isinstance(document, dict)
        and document.get(PROTECTED_REVIEW_KEY) == rebuilt.get(PROTECTED_REVIEW_KEY)
        and document.get("experiment_plan_sha256") == rebuilt["plan_sha256"]
        and document.get("model_targets_sha256") == rebuilt["targets_sha256"]
        and document.get(PROCESS_PROFILE_KEY) == rebuilt.get(PROCESS_PROFILE_KEY),
        "Report is not bound to this frozen experiment",
    )
    from potbot.evaluation.agentic_gold_authentication import authenticated_experiment_review

    if set((QWEN_ATOMIC_VARIANT, *QWEN_NATIVE_WORKFLOW_ARMS)).intersection(rebuilt["variants"]):
        _require(
            document.get("transport_profiles") == rebuilt.get("transport_profiles"),
            "Report does not retain its frozen Qwen transport profile",
        )
    gold = authenticated_experiment_review(suite, evidence)
    if gold is not None:
        _require(
            canonical_json(document.get("candidate_dataset_review")) == canonical_json(gold),
            "Report does not retain its authenticated candidate gold",
        )
    holdout = rebuilt.get("protected_holdout")
    if holdout is not None:
        _require(
            canonical_json(document.get("protected_holdout")) == canonical_json(holdout),
            "Report does not retain its authenticated holdout release",
        )
    indexed = validated_atomic_observations(
        document,
        suite,
        models,
        variants=tuple(plan["variants"]),
        repeat=plan["repeat"],
    )
    deployment = summarise_ollama_deployment(indexed.values())
    summary = document.get("summary")
    if isinstance(summary, dict) and "ollama_deployment" in summary:
        _require(
            deployment is not None
            and canonical_json(summary["ollama_deployment"]) == canonical_json(deployment),
            "Reported Ollama deployment summary differs from its regraded observations",
        )
    groups: dict[tuple[str, str, str, str, str], list[Any]] = defaultdict(list)
    cases = {case.id: case for case in suite.cases}
    missing = uncertain = mismatched = failed = completed = 0
    known_cost = 0
    unknown_cost = 0
    for cell in rebuilt["cells"]:
        key = (cell["model_id"], cell["case_id"], cell["variant"], cell["trial"])
        row = indexed.get(key)
        case = cases[cell["case_id"]]
        groups[
            (
                (case.context or {})["atomic_kind"],
                case.role,
                case.split,
                cell["model_id"],
                cell["variant"],
            )
        ].append((case.id, row))
        if row is None:
            missing += 1
        elif row.status == "indeterminate":
            uncertain += 1
        elif row.status == "identity_mismatch":
            mismatched += 1
        else:
            completed += 1
            failed += int(row.score != 1)
        if row is None or row.billed_microunits is None:
            unknown_cost += 1
        else:
            known_cost += row.billed_microunits
    comparisons = []
    observed_models = {m.id for m in models if m.backend == "loopback_ollama_v1"}
    for (kind, role, split, model, variant), group in sorted(groups.items()):
        by_case: dict[str, list[Any]] = defaultdict(list)
        for case_id, row in group:
            by_case[case_id].append(row)
        complete = sum(
            all(row is not None and row.status == "completed" for row in rows)
            for rows in by_case.values()
        )
        passed = sum(
            all(row is not None and row.status == "completed" and row.score == 1 for row in rows)
            for rows in by_case.values()
        )
        process_coverage = {}
        if PROCESS_PROFILE_KEY in rebuilt and model in observed_models:
            process_coverage = {
                "attempts_with_process_memory": sum(
                    row is not None
                    and row.ollama_deployment is not None
                    and row.ollama_deployment.process_memory is not None
                    for _, row in group
                )
            }
        comparisons.append(
            {
                "atomic_kind": kind,
                "role": role,
                "split": split,
                "model_id": model,
                "variant": variant,
                "planned_attempts": len(group),
                "distinct_cases": len(by_case),
                "complete_cases": complete,
                "all_repeats_passed_cases": passed,
                "verified_pass_fraction_of_planned_cases": passed / len(by_case),
                **process_coverage,
            }
        )
    return {
        "schema": "potbot.atomic-experiment-audit/1",
        "plan_sha256": rebuilt["plan_sha256"],
        "report_sha256": content_hash(document),
        "planned_attempts": len(rebuilt["cells"]),
        "completed_attempts": completed,
        "failed_rubric_attempts": failed,
        "missing_attempts": missing,
        "indeterminate_attempts": uncertain,
        "identity_mismatch_attempts": mismatched,
        "observed_billed_subtotal_microunits": known_cost,
        "unknown_billing_attempts": unknown_cost,
        "total_billed_microunits": None if unknown_cost else known_cost,
        "complete_for_analysis": not (missing or uncertain or mismatched),
        "cohorts": comparisons,
        **({"ollama_deployment": deployment} if deployment is not None else {}),
        **(
            {PROCESS_PROFILE_KEY: rebuilt[PROCESS_PROFILE_KEY]}
            if PROCESS_PROFILE_KEY in rebuilt
            else {}
        ),
        **(
            {"paired_checked_prompts": paired_results(suite, models, plan["repeat"], indexed)}
            if "checked_synthesis" in rebuilt
            else {}
        ),
        **(
            {"paired_research_context": paired_results(suite, models, plan["repeat"], indexed)}
            if "research_context" in rebuilt
            else {}
        ),
        **(
            {
                "paired_prepared_workflow": paired_results(
                    suite, models, plan["repeat"], indexed, prepared_workflow=True
                )
            }
            if "prepared_workflow" in rebuilt
            else {}
        ),
        "uncovered_atomic_kinds": sorted(
            {kind.name for kind in ATOMIC_KINDS}
            - {(case.context or {})["atomic_kind"] for case in suite.cases}
        ),
        "prior_registration_authenticated": False,
        "qualified": False,
        "automatic_routing_changes": 0,
        **({"authenticated_gold_review": gold} if gold is not None else {}),
        **({"protected_holdout": holdout} if holdout is not None else {}),
        "unknown_measurements": [
            "server_loaded_identity",
            "peak_ram",
            "peak_vram",
            *(["independent_gold_authentication"] if gold is None else []),
            "holdout_isolation",
        ],
    }
