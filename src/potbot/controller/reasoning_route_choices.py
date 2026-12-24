"""Resolve explicitly ordered, independently reviewed alternatives before the first dispatch."""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID

from potbot.controller.reasoning_step_selection import (
    choose_configuration,
    recent_grades,
    step_scope,
    trial_available,
    workload_digest,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.model_routing import bind_route_request
from potbot.domain.model_specialization import stage_requirement, stage_specializations
from potbot.domain.operation_workbench import canonical_uuid, parse_request
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.routing_evidence import Candidate
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.evaluation.routing_probes import difficulty
from potbot.models.prompt_compiler import CHECKED_FACTS_PREPARED
from potbot.models.providers.contracts import OLLAMA_CPU_PROVIDER
from potbot.models.providers.ollama_cpu import DEFAULT_SEED, DEFAULT_TEMPERATURE
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT


def split_route_choices(plan: object) -> tuple[object, dict[str, list[dict[str, Any]]], str | None]:
    """Strip the optional shortlist before validating the ordinary three-stage plan."""
    if (
        not isinstance(plan, dict)
        or not isinstance(plan.get("stages"), list)
        or not any(isinstance(stage, dict) and "fallbacks" in stage for stage in plan["stages"])
    ):
        return plan, {}, None
    raw = canonical_json(plan)
    try:
        size = len(raw.encode())
    except UnicodeEncodeError:
        raise InvalidInputError("Stage alternatives must be valid UTF-8") from None
    if size > 32768:
        raise InvalidInputError("Stage alternatives must fit the original plan bound")
    normalized = json.loads(raw)
    choices = {}
    seen = set()
    for stage in normalized["stages"]:
        if not isinstance(stage, dict) or not isinstance(stage.get("role"), str):
            raise InvalidInputError("Each stage needs an explicit role")
        policy = canonical_uuid(stage.get("policy_id"))
        if policy in seen:
            raise InvalidInputError("A policy can occupy only one place in the plan")
        seen.add(policy)
        if "fallbacks" not in stage:
            continue
        items = stage.pop("fallbacks")
        if not isinstance(items, list) or not 1 <= len(items) <= 2:
            raise InvalidInputError("Supply one or two explicit stage fallbacks")
        options = []
        primary = parse_request(stage.get("request"))
        for item in items:
            if not isinstance(item, dict) or set(item) != {"policy_id", "request"}:
                raise InvalidInputError("A fallback needs a policy and exact request template")
            fallback = canonical_uuid(item["policy_id"])
            spec = parse_request(item["request"])
            if (
                fallback in seen
                or spec.episode_id != primary.episode_id
                or spec.job_type != primary.job_type
            ):
                raise InvalidInputError(
                    "Fallbacks must be distinct and use the same task and execution type"
                )
            if spec.job_type == "model.generate" and (
                len(spec.selected_models) != 1
                or len(primary.selected_models) != 1
                or spec.selected_models[0]["role"] not in stage_specializations(stage)
                or primary.selected_models[0]["role"] not in stage_specializations(stage)
                or spec.input != primary.input
            ):
                raise InvalidInputError(
                    "Hosted alternatives must keep the stage role and request limits"
                )
            if spec.job_type == "cog.execute" and (
                spec.input.get("type_ref") != primary.input.get("type_ref")
                or spec.input["agent_id"] != primary.input["agent_id"]
                or spec.input["repository_state_id"] != primary.input["repository_state_id"]
                or not isinstance(primary.input.get("value"), dict)
                or not isinstance(spec.input.get("value"), dict)
                or {
                    k: v
                    for k, v in spec.input["value"].items()
                    if k not in {"deployment_sha256", "model"}
                }
                != {
                    k: v
                    for k, v in primary.input["value"].items()
                    if k not in {"deployment_sha256", "model"}
                }
            ):
                raise InvalidInputError(
                    "Native fallbacks must keep the request contract and limits"
                )
            seen.add(fallback)
            options.append({"policy_id": str(fallback), "request": spec.to_dict()})
        choices[stage["role"]] = options
    return normalized, choices, content_hash(plan)


def protected_study_choice(
    plan: dict[str, Any],
    stage: dict[str, Any],
    policies: dict[str, dict[str, Any]],
    eligible: list[str],
    *,
    scope: dict[str, Any] | None = None,
) -> tuple[str, dict[str, str]] | None:
    """Match a study-backed recipe to both independently accepted policies."""
    role = stage["role"]
    early = role in ("hypothesis_generator", "critic")
    if early and (scope is None or scope["workflow"] is None or scope["role"] != role):
        return None
    request = stage["request"]
    limits = request["input"]
    if (
        (not early and role != "synthesizer")
        or (plan.get("answer_check") or {}).get("kind") not in {"counts", "minimum_cost"}
        or request["job_type"] != "model.generate"
        or limits.get("temperature") not in (None, DEFAULT_TEMPERATURE)
        or limits.get("seed") not in (None, DEFAULT_SEED)
        or limits.get("top_p") is not None
        or eligible[0] != stage["policy_id"]
    ):
        return None

    baseline = policies[eligible[0]]
    if [model["provider"] for model in request["selected_models"]] != [OLLAMA_CPU_PROVIDER]:
        return None
    if early:
        if (
            baseline["recipe"]["variant"] != ROLE_SCHEMA_VARIANT
            or baseline["manifest"]["atomic_kind"] != "verify_workflow_output"
        ):
            return None
        step_pin = content_hash(scope)
    elif baseline["recipe"].get("context_profile") != CHECKED_FACTS_PREPARED:
        return None
    else:
        step_pin = None
    for policy_id in eligible[1:]:
        candidate = policies[policy_id]
        study = candidate["recipe"].get("protected_study")
        if (
            study is not None
            and candidate["manifest"]["atomic_kind"] == "verify_workflow_output"
            and candidate["manifest"]["evaluation_plan_sha256"] == study["study_sha256"]
            and candidate["manifest_sha256"] != baseline["manifest_sha256"]
            and study["baseline_manifest_sha256"] == baseline["manifest_sha256"]
            and study["audit_sha256"]
            == candidate["review_evidence_sha256"]
            == baseline["review_evidence_sha256"]
            and study["max_output_tokens"] == limits.get("max_output_tokens")
            and study.get("step_scope_sha256") == step_pin
        ):
            proof = {key: study[key] for key in ("study_sha256", "audit_sha256")}
            if step_pin is not None:
                proof.update(role=role, step_scope_sha256=step_pin)
            return policy_id, proof
    return None


def qualified_policy_order(
    options: list[dict[str, Any]],
    eligible: list[str],
    ranked: list[Candidate],
    specialization: str,
) -> list[str]:
    """Intersect fresh benchmark candidates with independently reviewed exact policies.

    No generated candidate is granted authority, and the regular checked
    request, policy, resource and disclosure fences still run before dispatch.
    """
    identities: dict[tuple[str, str], list[str]] = {}
    for option in options:
        request = option["request"]
        if request["job_type"] != "model.generate" or option["policy_id"] not in eligible:
            continue
        selected = request["selected_models"][0]
        if selected["role"] != specialization:
            continue
        key = (selected["provider"], selected["model"])
        identities.setdefault(key, []).append(option["policy_id"])
    return list(
        dict.fromkeys(
            policy
            for candidate in ranked
            if candidate.granted and specialization in candidate.roles
            for policy in identities.get((candidate.provider, candidate.name), [])
        )
    )


def select_stage_routes(
    conn: Any,
    actor: WorkspaceContext,
    plan: dict[str, Any],
    choices: dict[str, list[dict[str, Any]]],
    *,
    qualify: Callable[..., list[Candidate]] | None = None,
) -> dict[str, Any]:
    """Select once from the caller's ordered admitted policies. Later fences still apply."""
    from potbot.controller.model_route_bindings import compile_route_request

    decisions = {}
    facts = {k: plan[k] for k in ("task", "constraints", "evidence")} | {"context": {}}
    for phase, stage in enumerate(plan["stages"]):
        role = stage["role"]
        requirement = stage_requirement(stage)
        if role not in choices and requirement is None:
            continue
        if requirement is not None and (
            qualify is None or stage["request"]["job_type"] != "model.generate"
        ):
            raise StateMismatchError(
                "Explicit step requirements need enabled qualified model generation"
            )
        options = [
            {"policy_id": stage["policy_id"], "request": stage["request"]},
            *choices.get(role, []),
        ]
        rows = conn.execute(
            "SELECT p.id,p.epoch,p.manifest,p.manifest_sha256,p.reviewer_id,p.stage,r.recipe,"
            "active.id AS review_id,v.evidence_sha256 AS review_evidence_sha256,"
            "EXISTS(SELECT 1 FROM model_route_canaries c WHERE c.workspace_id=p.workspace_id "
            "AND c.candidate_id=p.id) AS reserved_canary FROM model_route_policies p "
            "JOIN model_route_prompt_recipes r ON r.workspace_id=p.workspace_id AND r.policy_id=p.id "
            "CROSS JOIN LATERAL (SELECT model_route_current(p.workspace_id,p.id) AS id) active "
            "LEFT JOIN model_route_reviews v ON v.workspace_id=p.workspace_id AND v.id=active.id "
            "WHERE p.workspace_id=%s AND p.principal_id=%s AND p.id=ANY(%s::uuid[])",
            (actor.workspace_id, actor.principal_id, [UUID(item["policy_id"]) for item in options]),
        ).fetchall()
        policies = {str(row["id"]): row for row in rows}
        if len(policies) != len(options):
            raise ScopeDeniedError("Each stage alternative requires an owned compiled policy")
        scopes = set()
        candidates = []
        eligible_ids: list[str] = []
        pins: dict[str, str] = {}
        for option in options:
            row = policies[option["policy_id"]]
            manifest, recipe = row["manifest"], row["recipe"]
            if manifest["role"] not in stage_specializations(stage) or recipe["role"] != role:
                raise StateMismatchError("A stage alternative has a different reasoning role")
            scopes.add(
                (
                    row["reviewer_id"],
                    manifest["atomic_kind"],
                    manifest["evaluation_plan_sha256"],
                    recipe["output_contract"],
                    recipe["variant"] == ROLE_SCHEMA_VARIANT,
                )
            )
            exact, _ = compile_route_request(recipe, facts, option["request"], fill=True)
            bind_route_request(manifest["baseline"], exact)
            eligible = (
                row["stage"] == "shadow"
                and row["review_id"] is not None
                and not row["reserved_canary"]
            )
            candidates.append(
                {
                    "policy_id": option["policy_id"],
                    "model": recipe["model"],
                    "specialization": manifest["role"],
                    "epoch": row["epoch"],
                    **(
                        {"context_profile": recipe["context_profile"]}
                        if recipe.get("context_profile")
                        else {}
                    ),
                    "review_id": str(row["review_id"]) if row["review_id"] else None,
                    "status": "canary_only"
                    if row["reserved_canary"]
                    else "available"
                    if eligible
                    else "held",
                }
            )
            if eligible:
                eligible_ids.append(option["policy_id"])
                pins[option["policy_id"]] = content_hash(
                    [option["policy_id"], row["epoch"], str(row["review_id"])]
                )

        if len(scopes) != 1:
            raise StateMismatchError(
                "Stage alternatives require the same reviewer, evaluation plan, task kind and output contract"
            )
        if not eligible_ids:
            raise StateMismatchError(
                "No currently admitted model among the named stage alternatives"
            )
        selection: dict[str, Any] = {"candidates": candidates}
        scope = step_scope(plan, phase)
        if qualify is not None and stage["request"]["job_type"] == "model.generate":
            specialization = stage_specializations(stage)[0]
            query = canonical_json(
                {
                    "role": role,
                    "task": plan["task"],
                    "constraints": plan["constraints"],
                    "evidence": plan["evidence"],
                }
            )
            level = (
                difficulty(query)
                if requirement is None or requirement.difficulty == "auto"
                else requirement.difficulty
            )
            ranked = (
                qualify(actor, specialization, query)
                if requirement is None
                else qualify(actor, specialization, query, level)
            )
            ordered = qualified_policy_order(options, eligible_ids, ranked, specialization)
            if not ordered:
                raise StateMismatchError(
                    "No currently qualified, independently reviewed specialist alternative"
                )
            # Lightweight-first by benchmark order. The immutable plan retains the
            # selected review and ordinary runtime validation; no retry authority.
            selected_id = ordered[0]
            # Bind each named candidate to the exact qualifying runtime, not merely its tag.
            runtime_pins = {}
            for option in options:
                pid = option["policy_id"]
                if pid not in ordered:
                    continue
                model = option["request"]["selected_models"][0]
                matches = {
                    route_runtime_identity(actor, item)
                    for item in ranked
                    if item.granted
                    and specialization in item.roles
                    and (item.provider, item.name) == (model["provider"], model["model"])
                }
                if len(matches) != 1:
                    raise StateMismatchError("Qualified stage runtime is ambiguous")
                runtime_pins[pid] = matches.pop()
            selection["runtime_pins"] = runtime_pins
            # Only plain model-only siblings with the same prompt/context contract
            # can be repeated after confirmed invalid output.
            first_recipe = policies[selected_id]["recipe"]
            if not first_recipe.get("context_profile") and not first_recipe.get("protected_study"):
                selection["fallback_requests"] = [
                    option
                    for pid in ordered[1:]
                    for option in options
                    if option["policy_id"] == pid
                    and not policies[pid]["recipe"].get("context_profile")
                    and not policies[pid]["recipe"].get("protected_study")
                    and policies[pid]["recipe"]["variant"] == first_recipe["variant"]
                    and runtime_pins[pid] != runtime_pins[selected_id]
                ]
            selection["qualification"] = {
                "specialization": specialization,
                "difficulty": level,
                "ordered_policy_ids": ordered,
            }
            if requirement is not None:
                selection["model_requirement"] = requirement.to_dict()
            grades = recent_grades(
                conn, actor, UUID(stage["request"]["episode_id"]), phase, scope, eligible_ids
            )
            selection["learning"] = {
                "scope": scope,
                "reason": "qualified_specialization",
                "sample_window": 32,
                "tasks": {
                    p: {
                        "passed": sum(g.passed for g in rows),
                        "failed": sum(not g.passed for g in rows),
                    }
                    for p, rows in grades.items()
                },
            }
            stage.update(next(option for option in options if option["policy_id"] == selected_id))
            selection["selected_policy_id"] = selected_id
            decisions[role] = selection
            continue
        episode_id = UUID(stage["request"]["episode_id"])
        grades = recent_grades(conn, actor, episode_id, phase, scope, eligible_ids)
        selected_id, selection["learning"] = choose_configuration(
            eligible_ids,
            grades,
            scope,
            pins,
            workload_digest(plan),
            partial(trial_available, conn, actor, episode_id, role),
            protected_study=protected_study_choice(
                plan, stage, policies, eligible_ids, scope=scope
            ),
        )
        stage.update(next(option for option in options if option["policy_id"] == selected_id))
        selection["selected_policy_id"] = selected_id
        decisions[role] = selection
    return decisions
