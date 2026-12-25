"""Explain the three frozen stage choices without opening prompts or evaluating a route."""

from __future__ import annotations

import re
from typing import Any, cast
from uuid import UUID

from potbot.controller.reasoning_step_selection import workflow_identity
from potbot.controller.routed_reasoning import ROLES
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.jobs import MAX_SAFE_INTEGER
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database

_HASH = re.compile("[0-9a-f]{64}")
_REASONS = {
    "declared_order",
    "qualified_specialization",
    "no_new_comparison",
    "comparison_trial",
    "verified_alternative",
    "repeated_input_trial",
    "lower_verified_cost",
    "lower_reported_tokens",
    "signed_protected_study",
}
_USAGE = {"lower_verified_cost": "money_microunits", "lower_reported_tokens": "provider_tokens"}


def _require(valid: bool) -> None:
    if not valid:
        raise StateMismatchError("The frozen reasoning route evidence is inconsistent")


def _count(value: Any, limit: int = 32) -> int:
    _require(type(value) is int and 0 <= value <= limit)
    return int(value)


def _digest(value: Any) -> str:
    _require(isinstance(value, str) and _HASH.fullmatch(value) is not None)
    return str(value)


def _identity(value: Any) -> str:
    _require(isinstance(value, str) and str(UUID(value)) == value)
    return str(value)


def _profile(row: dict[str, Any], role: str) -> dict[str, Any]:
    model = row["model"]
    _require(row["step"] == role and isinstance(model, str) and 0 < len(model) <= 512)
    _require(model.isprintable() and type(row["review_current"]) is bool)
    review_id = row["review_id"]
    if row["review_current"]:
        _require(review_id is not None)
    history = {
        field: _count(row[field])
        for field in (
            "attempts",
            "tasks",
            "adopted",
            "completed_workflows",
            "fact_passes",
            "fact_failures",
            "reviewed_acceptable",
            "reviewed_regression",
            "reviewed_inconclusive",
        )
    }
    attempts = history["attempts"]
    _require(history["tasks"] <= attempts)
    _require(max(history["completed_workflows"], history["adopted"]) <= attempts)
    _require(history["fact_passes"] + history["fact_failures"] <= attempts)
    _require(sum(v for k, v in history.items() if k.startswith("reviewed_")) <= attempts)
    return {
        "policy_id": _identity(row["policy_id"]),
        "model": model,
        "epoch": _count(row["epoch"], MAX_SAFE_INTEGER),
        "review_id": _identity(review_id) if review_id is not None else None,
        "review_current": row["review_current"],
        "runtime_sha256": _digest(row["runtime_sha256"]),
        "recipe_sha256": _digest(row["recipe_sha256"]),
        "evaluation_plan_sha256": _digest(row["evaluation_plan_sha256"]),
        "history": history,
        "comparable_tasks": None,
    }


def _evidence(
    learning: dict[str, Any],
    eligible: list[dict[str, Any]],
    selected: dict[str, Any],
    role: str,
    workflow: dict[str, Any] | None,
) -> dict[str, Any]:
    scope = learning["scope"]
    _require(scope["role"] == role and scope["workflow"] == workflow)
    reason = learning["reason"]
    _require(reason in _REASONS and learning["sample_window"] == 32)
    grades = learning["tasks"]
    _require(set(grades) == {c["policy_id"] for c in eligible})
    total = 0
    for item in eligible:
        record = grades[item["policy_id"]]
        counts = {key: _count(record[key]) for key in ("passed", "failed")}
        total += sum(counts.values())
        item["comparable_tasks"] = counts
    _require(total <= 32)
    first = eligible[0]["comparable_tasks"]
    chosen = selected["comparable_tasks"]
    if reason != "qualified_specialization":
        _require((selected is eligible[0]) == (reason in {"declared_order", "no_new_comparison"}))
    result: dict[str, Any] = {"reason": reason}
    if reason in {"comparison_trial", "verified_alternative", "no_new_comparison"}:
        _require(first["failed"] >= 2)
    if reason in {"comparison_trial", "repeated_input_trial"}:
        primary = eligible[0]
        pin = content_hash([primary["policy_id"], primary["epoch"], primary["review_id"]])
        _require(learning["trial_scope"] == content_hash([scope, pin]))
        _digest(learning["trial_key"])
    if reason == "verified_alternative":
        _require(chosen["passed"] >= 2)
    if reason in _USAGE or reason == "repeated_input_trial":
        _require(first["passed"] >= 2 and not first["failed"] and not chosen["failed"])
    if reason in _USAGE:
        usage = learning["usage_comparison"]
        _require(usage["metric"] == _USAGE[reason])
        matched = _count(usage["matched_inputs"])
        _require(2 <= matched <= min(first["passed"], chosen["passed"]))
        baseline = _count(usage["first_total"], MAX_SAFE_INTEGER)
        lower = _count(usage["selected_total"], MAX_SAFE_INTEGER)
        _require(lower < baseline)
        result["usage_comparison"] = {
            "metric": _USAGE[reason],
            "matched_inputs": matched,
            "first_total": baseline,
            "selected_total": lower,
        }
    if reason == "signed_protected_study":
        proof = learning["protected_study"]
        _require(not chosen["failed"])
        result["study_sha256"] = _digest(proof["study_sha256"])
        _require(result["study_sha256"] == selected["evaluation_plan_sha256"])
        result["audit_sha256"] = _digest(proof["audit_sha256"])
        if role != "synthesizer":
            _require(proof["role"] == role and workflow is not None)
            _require(proof["step_scope_sha256"] == content_hash(scope))
            result["step_scope_sha256"] = proof["step_scope_sha256"]
    return result


def _stage(
    role: str,
    policy: str,
    snapshot: dict[str, Any],
    choice: dict[str, Any] | None,
    workflow: dict[str, Any] | None,
) -> dict[str, Any]:
    selected = _profile(snapshot, role)
    _require(selected["policy_id"] == policy)
    alternatives = snapshot["alternatives"]
    _require(isinstance(alternatives, list) and len(alternatives) <= 2)
    stage: dict[str, Any] = {
        "role": role,
        "selected": selected,
        "fallbacks": [],
        "excluded": [],
        "reason": "single_plan",
    }
    if choice is None:
        _require(not alternatives)
        return stage

    profiles = [selected, *(_profile(alt, role) for alt in alternatives)]
    by_id = {item["policy_id"]: item for item in profiles}
    options = choice["candidates"]
    _require(choice["selected_policy_id"] == policy and isinstance(options, list))
    _require(
        (1 if "model_requirement" in choice else 2) <= len(options) == len(by_id) == len(profiles)
    )
    eligible: list[dict[str, Any]] = []
    # The history SQL sorts alternatives by policy ID. Only the original
    # shortlist retains the operator's order, including a displaced primary.
    for option in options:
        profile = by_id.pop(option["policy_id"])
        status = option["status"]
        _require(status in {"available", "held", "canary_only"})
        _require(
            profile["model"] == option["model"]
            and profile["epoch"] == _count(option["epoch"], MAX_SAFE_INTEGER)
        )
        _require(profile["evaluation_plan_sha256"] == selected["evaluation_plan_sha256"])
        if status != "available":
            _require(not profile["review_current"])
            stage["excluded"].append({**profile, "status": status})
            continue
        _require(profile["review_current"] and profile["review_id"] == option["review_id"])
        eligible.append(profile)
        if profile is not selected:
            stage["fallbacks"].append(profile)
    _require(any(item is selected for item in eligible))
    if "learning" in choice:
        stage.update(_evidence(choice["learning"], eligible, selected, role, workflow))
    else:
        stage["reason"] = "unrecorded"
    if stage["reason"] == "qualified_specialization":
        from potbot.domain.model_specialization import ModelRequirement, node_roles
        from potbot.evaluation.routing_probes import LEVELS

        qualified = choice.get("qualification")
        _require(isinstance(qualified, dict))
        qualified = cast(dict[str, Any], qualified)
        _require(set(qualified) == {"specialization", "difficulty", "ordered_policy_ids"})
        requirement = (
            ModelRequirement.parse(choice["model_requirement"])
            if "model_requirement" in choice
            else None
        )
        expected = requirement.specialization if requirement is not None else node_roles(role)[0]
        # Before synthesis became an independent specialization, a frozen
        # synthesizer route could record reasoning without an explicit step
        # requirement. Preserve that historical *report* without reclassifying
        # those receipts or permitting them to qualify a new synthesis route.
        legacy_synthesis_mapping = (
            role == "synthesizer"
            and requirement is None
            and qualified["specialization"] == "reasoning"
        )
        _require(qualified["specialization"] == expected or legacy_synthesis_mapping)
        if legacy_synthesis_mapping:
            stage["legacy_specialization_mapping"] = True
        if requirement is not None:
            _require(
                requirement.difficulty == "auto"
                or qualified["difficulty"] == requirement.difficulty
            )
            stage["model_requirement"] = requirement.to_dict()
        _require(qualified["difficulty"] in LEVELS)
        order = qualified["ordered_policy_ids"]
        _require(isinstance(order, list) and 1 <= len(order) <= len(eligible))
        _require(all(isinstance(p, str) for p in order) and len(order) == len(set(order)))
        qualified_by_id = {item["policy_id"]: item for item in eligible}
        _require(order[0] == policy and set(order) <= set(qualified_by_id))
        stage["qualification"] = qualified
        stage["fallbacks"] = [qualified_by_id[p] for p in order[1:]]
        stage["excluded"].extend(
            {**item, "status": "not_qualified"}
            for item in eligible
            if item["policy_id"] not in order
        )
    return stage


def _report(row: dict[str, Any]) -> dict[str, Any]:
    frozen = row["route_choices"] if row["route_choices"] is not None else {}
    choices = frozen.get("stages", {})
    _require(isinstance(choices, dict) and set(choices) <= set(ROLES))
    _require(all(isinstance(choice, dict) for choice in choices.values()))
    step = workflow_identity(frozen["workflow_step"]) if "workflow_step" in frozen else None
    history = row["step_history"]
    stages: list[dict[str, Any]]
    if history is None:
        stages = [
            {
                "role": role,
                "selected": None,
                "fallbacks": [],
                "excluded": [],
                "reason": "no_snapshot",
            }
            for role in ROLES
        ]
    else:
        _require(isinstance(history, list) and len(history) == len(ROLES))
        _require(len(row["policies"]) == len(ROLES) == len(set(row["policies"])))
        stages = [
            _stage(role, policy, snapshot, choices.get(role), step)
            for role, policy, snapshot in zip(ROLES, row["policies"], history, strict=True)
        ]
    return {
        "schema": "potbot-reasoning-routes/v1",
        "basis": "plan_start",
        "workflow_step": step,
        "stages": stages,
    }


def reasoning_routes(database: Database, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
    """Read one owned snapshot. No current policy, provider or task content is needed."""
    with database.transaction(actor) as conn:
        row = conn.execute(
            """SELECT r.route_choices, r.step_history,
                ARRAY(SELECT stage->>'policy_id'
                      FROM jsonb_array_elements(r.plan->'stages') WITH ORDINALITY AS s(stage,n)
                      ORDER BY n) AS policies
               FROM routed_reasoning_runs r
               WHERE r.workspace_id=%s AND r.principal_id=%s AND r.id=%s""",
            (actor.workspace_id, actor.principal_id, run_id),
        ).fetchone()
    if row is None:
        raise ScopeDeniedError("Owned routed reasoning run is unavailable")
    try:
        return _report(row)
    except (KeyError, TypeError, ValueError, AttributeError, InvalidInputError):
        raise StateMismatchError("The frozen reasoning route evidence is inconsistent") from None
