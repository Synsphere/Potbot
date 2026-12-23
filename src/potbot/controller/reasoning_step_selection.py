"""Choose among admitted stage recipes using verified outcomes of ordinary work."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.jobs import MAX_SAFE_INTEGER
from potbot.domain.serialization import content_hash
from potbot.models.research_step import RESEARCH_FACTS

WORKFLOW_STEP = "potbot-workflow-step/v1"
_STEP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
_REVISION = re.compile(r"[0-9a-f]{64}\Z")


def workflow_identity(step: object) -> dict[str, Any]:
    if (
        not isinstance(step, dict)
        or set(step) != {"schema", "workflow_revision", "skill_revision", "step_id"}
        or step["schema"] != WORKFLOW_STEP
        or not isinstance(step["step_id"], str)
        or not _STEP_ID.fullmatch(step["step_id"])
        or not isinstance(step["workflow_revision"], str)
        or not _REVISION.fullmatch(step["workflow_revision"])
        or (
            step["skill_revision"] is not None
            and (
                not isinstance(step["skill_revision"], str)
                or not _REVISION.fullmatch(step["skill_revision"])
            )
        )
    ):
        raise InvalidInputError("A workflow step requires one stable ID and exact revisions")
    return {k: step[k] for k in ("workflow_revision", "skill_revision", "step_id")}


def step_scope(plan: dict[str, Any], phase: int) -> dict[str, Any]:
    """Describe comparable work without carrying observations or quotes across tasks."""
    records = plan["evidence"]
    workflow = workflow_identity(plan["workflow_step"]) if "workflow_step" in plan else None
    kinds = sorted(
        {
            r["facts"]["kind"]
            for r in records
            if isinstance(r, dict)
            and r.get("schema") == RESEARCH_FACTS
            and isinstance(r.get("facts"), dict)
            and r["facts"].get("kind") in ("counts", "minimum_cost")
        }
    )
    check = (plan.get("answer_check") or {}).get("kind")
    stage = plan["stages"][phase]
    req = stage["request"]
    limits = req["input"]
    if req["job_type"] == "cog.execute":
        limits = {k: v for k, v in limits.items() if k not in {"operation_ref", "profile_sha256"}}
        limits["value"] = {
            k: v for k, v in limits["value"].items() if k not in {"model", "deployment_sha256"}
        }
    return {
        "workflow": workflow,
        "task_template_sha256": None
        if workflow or (check and phase == 2)
        else content_hash(plan["task"]),
        "role": stage["role"],
        **(
            {"model_requirement": stage["model_requirement"]}
            if "model_requirement" in stage
            else {}
        ),
        "check_kind": check,
        "research_kinds": kinds,
        "constraints_sha256": content_hash(plan["constraints"]),
        "request_limits_sha256": content_hash(limits),
    }


@dataclass(frozen=True, slots=True)
class TaskGrade:
    episode_id: UUID
    decision_id: UUID
    passed: bool
    workload_sha256: str
    input_sha256: str | None
    cost_microunits: int | None
    reported_tokens: int | None = None
    estimated_microunits: int | None = None


def _recorded_amount(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_SAFE_INTEGER else None


def workload_digest(plan: dict[str, Any]) -> str:
    return content_hash(
        {k: plan.get(k) for k in ("task", "constraints", "evidence", "answer_check")}
    )


def recent_grades(
    conn: Any,
    actor: WorkspaceContext,
    episode_id: UUID,
    phase: int,
    scope: dict[str, Any],
    policies: Sequence[str],
    *,
    include_current_episode: bool = False,
) -> dict[str, list[TaskGrade]]:
    """Take at most 32 recent allocated runs per stage and retain one grade per task."""
    grades: dict[str, list[TaskGrade]] = {p: [] for p in policies}
    rows = conn.execute(
        """WITH recent AS MATERIALIZED (
            SELECT h.id,h.plan,h.route_choices->'workflow_step' AS workflow_step,h.episode_id,h.contract_revision_id,h.results,h.fact_verdict,h.state,h.updated_at, routed_reasoning_effective_stage(h,%s)->>'policy_id' AS effective_policy
            FROM routed_reasoning_runs h JOIN episodes e ON e.workspace_id=h.workspace_id AND e.id=h.episode_id
            JOIN episodes task ON task.workspace_id=e.workspace_id AND task.repository_id=e.repository_id AND task.id=%s
            WHERE h.workspace_id=%s AND h.principal_id=%s
            AND (h.episode_id<>task.id OR %s)
            AND h.state IN ('completed','blocked','interrupted')
            AND routed_reasoning_effective_stage(h,%s)->>'policy_id'=ANY(%s::text[])
            ORDER BY h.updated_at DESC,h.id DESC LIMIT 32
        ) SELECT h.plan,h.workflow_step,h.episode_id,d.id AS decision_id,d.policy_id,c.facts,
            CASE WHEN u.origin IN ('measured','provider_reported') THEN u.amounts->'money_microunits' END AS cost,
            CASE WHEN u.origin='conservative_estimate' THEN u.amounts->'money_microunits' END AS estimate,
            CASE WHEN i.result->'usage'->>'origin'='provider_reported'
                 AND i.result->'usage'->'total_tokens'=u.amounts->'tokens'
                 AND u.origin IN ('measured','provider_reported','conservative_estimate')
                 THEN i.result->'usage'->'total_tokens' END AS reported_tokens,
            CASE WHEN v.verdict='regression' THEN false WHEN v.verdict='inconclusive' THEN NULL
                 WHEN %s=2 AND h.plan ? 'answer_check' THEN h.fact_verdict
                 WHEN v.verdict='acceptable' AND h.state='completed'
                     AND h.results->%s->>'decision_id'=d.id::text THEN true END AS passed
        FROM recent h JOIN model_route_decisions d ON d.workspace_id=%s AND d.principal_id=%s
            AND d.episode_id=h.episode_id AND d.contract_revision_id=h.contract_revision_id
            AND d.policy_id=h.effective_policy::uuid
            AND d.allocation_key=routed_reasoning_effective_key(
                d.workspace_id,d.principal_id,h.id,%s::int,d.policy_id::text)
        JOIN model_route_policies p ON p.workspace_id=d.workspace_id AND p.id=d.policy_id
            AND d.epoch=p.epoch AND d.review_id=model_route_current(p.workspace_id,p.id)
        LEFT JOIN model_route_outcome_reviews v ON v.workspace_id=d.workspace_id AND v.decision_id=d.id AND v.policy_id=d.policy_id
        LEFT JOIN model_route_compiled_prompts c ON (c.workspace_id,c.principal_id,c.decision_id)=(d.workspace_id,d.principal_id,d.id)
        LEFT JOIN jobs j ON (j.workspace_id,j.owner_principal_id,j.id)=(d.workspace_id,d.principal_id,d.job_id)
            AND j.operation_check_id=d.check_job_id AND j.job_type='model.generate' AND j.state='succeeded'
        LEFT JOIN hosted_requests q ON q.workspace_id=j.workspace_id AND q.job_id=j.id
            AND j.result->'invocation_ids'=jsonb_build_array(q.id::text)
        LEFT JOIN hosted_invocations i ON (i.workspace_id,i.id)=(q.workspace_id,q.id) AND i.status='completed'
            AND i.result->>'finish_reason'='stop' AND i.result->>'model'=j.selected_models->0->>'model'
            AND i.result->>'provider'=j.selected_models->0->>'provider' AND i.result->>'role'=j.selected_models->0->>'role'
        LEFT JOIN budget_usage u ON (u.workspace_id,u.episode_id,u.reservation_id)=(i.workspace_id,d.episode_id,i.reservation_id)
            AND right(d.allocation_key,6)<>':retry'
        WHERE c.facts IS NOT NULL AND NOT (c.facts->'context' ? 'operator_constraints')
        ORDER BY COALESCE(v.created_at,h.updated_at) DESC,d.id DESC""",
        (
            phase,
            episode_id,
            actor.workspace_id,
            actor.principal_id,
            include_current_episode,
            phase,
            list(policies),
            phase,
            phase,
            actor.workspace_id,
            actor.principal_id,
            phase,
        ),
    ).fetchall()
    seen = set()
    for row in rows:
        key = (row["policy_id"], row["episode_id"])
        if row["passed"] is None or key in seen:
            continue
        try:
            metadata = (
                {"workflow_step": row["workflow_step"]} if row["workflow_step"] is not None else {}
            )
            old_scope = step_scope(row["plan"] | metadata, phase)
        except InvalidInputError:
            # Malformed historical plan metadata cannot supply a comparable result.
            continue
        if old_scope != scope:
            continue
        seen.add(key)
        grades[str(row["policy_id"])].append(
            TaskGrade(
                row["episode_id"],
                row["decision_id"],
                row["passed"],
                workload_digest(row["plan"]),
                content_hash(row["facts"]) if row["facts"] is not None else None,
                _recorded_amount(row["cost"]),
                _recorded_amount(row["reported_tokens"]),
                _recorded_amount(row["estimate"]),
            )
        )
    return grades


def trial_available(
    conn: Any, actor: WorkspaceContext, episode_id: UUID, role: str, stream: str, key: str
) -> bool:
    """Serialize the check with the run insert in the caller's READ COMMITTED transaction."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
        (f"{actor.workspace_id}/{actor.principal_id}/step-trial/{stream}",),
    )
    row = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM routed_reasoning_runs r JOIN episodes e ON (e.workspace_id,e.id)=(r.workspace_id,r.episode_id) "
        "JOIN episodes t ON t.workspace_id=e.workspace_id AND t.repository_id=e.repository_id AND t.id=%s "
        "WHERE r.workspace_id=%s AND r.principal_id=%s "
        "AND (route_choices->'stages'->%s->'learning'->>'trial_key'=%s OR (r.state='active' AND e.status='running' AND e.active_contract_id=r.contract_revision_id "
        "AND route_choices->'stages'->%s->'learning'->>'trial_scope'=%s))) AS taken",
        (episode_id, actor.workspace_id, actor.principal_id, role, key, role, stream),
    ).fetchone()
    return not row["taken"]


def measured_savings(first: list[TaskGrade], other: list[TaskGrade]) -> dict[str, Any] | None:
    if not other or any(not grade.passed for grade in (*first, *other)):
        return None

    def by_input(history: list[TaskGrade]) -> dict[str, TaskGrade]:
        result: dict[str, TaskGrade] = {}
        for grade in history:
            if grade.input_sha256 is not None:
                result.setdefault(grade.input_sha256, grade)
        return result

    a, b = by_input(first), by_input(other)
    shared = a.keys() & b.keys()
    if len(shared) < 2:
        return None
    use_cost = any(
        a[k].cost_microunits is not None or b[k].cost_microunits is not None for k in shared
    )
    baseline_total = alternative_total = 0
    seen_episodes: set[UUID] = set()
    for key in shared:
        baseline, alternative = a[key], b[key]
        episodes = {baseline.episode_id, alternative.episode_id}
        if use_cost:
            x, y = baseline.cost_microunits, alternative.cost_microunits
        else:
            baseline_estimate, alternative_estimate = (
                baseline.estimated_microunits,
                alternative.estimated_microunits,
            )
            if (
                baseline_estimate is None
                or alternative_estimate is None
                or alternative_estimate > baseline_estimate
            ):
                return None
            x, y = baseline.reported_tokens, alternative.reported_tokens
        if len(episodes) < 2 or episodes & seen_episodes or x is None or y is None or y >= x:
            return None
        seen_episodes.update(episodes)
        baseline_total += x
        alternative_total += y
    if baseline_total > MAX_SAFE_INTEGER:
        return None
    return {
        "matched_inputs": len(shared),
        "metric": "money_microunits" if use_cost else "provider_tokens",
        "first_total": baseline_total,
        "selected_total": alternative_total,
    }


def choose_configuration(
    eligible: list[str],
    grades: dict[str, list[TaskGrade]],
    scope: dict[str, Any],
    pins: dict[str, str],
    workload: str,
    available: Callable[[str, str], bool],
    *,
    protected_study: tuple[str, dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Use a verified study or comparable live outcomes to change the declared choice."""
    primary = eligible[0]
    first = grades[primary]
    decision: dict[str, Any] = {
        "scope": scope,
        "reason": "declared_order",
        "sample_window": 32,
        "tasks": {
            p: {"passed": sum(g.passed for g in rows), "failed": sum(not g.passed for g in rows)}
            for p, rows in grades.items()
        },
    }
    if protected_study is not None:
        candidate, receipt = protected_study
        if candidate in eligible[1:] and all(grade.passed for grade in grades[candidate]):
            decision.update(reason="signed_protected_study", protected_study=receipt)
            return candidate, decision
    if len(first) < 2 or len(eligible) == 1:
        return primary, decision
    stream = content_hash([scope, pins[primary]])
    if any(g.passed for g in first[:2]):
        if any(not g.passed for g in first):
            return primary, decision
        for candidate in eligible[1:]:
            savings = measured_savings(first, grades[candidate])
            if savings:
                reason = (
                    "lower_verified_cost"
                    if savings["metric"] == "money_microunits"
                    else "lower_reported_tokens"
                )
                decision.update(reason=reason, usage_comparison=savings)
                return candidate, decision
        # Naturally repeated paid work provides a comparison without scheduling an extra job.
        measured_work = {
            g.workload_sha256
            for g in first
            if g.cost_microunits is not None
            or (g.reported_tokens is not None and g.estimated_microunits is not None)
        }
        if len(measured_work) >= 2 and workload in measured_work:
            for candidate in eligible[1:]:
                history = grades[candidate]
                observed = {g.workload_sha256 for g in history}
                if (
                    any(not g.passed for g in history)
                    or workload in observed
                    or len(observed & measured_work) >= 2
                ):
                    continue
                key = content_hash([stream, pins[candidate], "repeated_input", workload])
                if available(stream, key):
                    decision.update(
                        reason="repeated_input_trial", trial_key=key, trial_scope=stream
                    )
                    return candidate, decision
        return primary, decision
    for candidate in eligible[1:]:
        history = grades[candidate]
        if len(history) >= 2 and all(g.passed for g in history[:2]):
            decision["reason"] = "verified_alternative"
            return candidate, decision
    for candidate in eligible[1:]:
        history = grades[candidate]
        if history and not history[0].passed:
            continue
        key = content_hash(
            {
                "trial_scope": stream,
                "alternative": pins[candidate],
                "primary_failure_task": str(first[0].episode_id),
                "last_success_task": str(history[0].episode_id) if history else None,
            }
        )
        if available(stream, key):
            decision.update(reason="comparison_trial", trial_key=key, trial_scope=stream)
            return candidate, decision
    decision["reason"] = "no_new_comparison"
    return primary, decision


def verify_selection_pin(conn: Any, actor: WorkspaceContext, decision: dict[str, Any]) -> None:
    """Check the review used to choose this baseline in the actual allocation transaction."""
    if not decision["allocation_key"].startswith("rrun-v1:"):
        return
    choice = conn.execute(
        """SELECT r.route_choices->'stages'->(r.plan->'stages'->r.stage_index->>'role') AS selected
           FROM model_route_decisions d CROSS JOIN LATERAL routed_reasoning_decision_current(d) r
           WHERE d.workspace_id=%s AND d.principal_id=%s AND d.id=%s""",
        (actor.workspace_id, actor.principal_id, decision["id"]),
    ).fetchone()["selected"]
    if choice and "learning" in choice:
        matched = next(
            (c for c in choice["candidates"] if c["policy_id"] == str(decision["policy_id"])), None
        )
        if (
            matched is None
            or (
                choice["selected_policy_id"] != matched["policy_id"]
                and matched["policy_id"]
                not in {item["policy_id"] for item in choice.get("fallback_requests", [])}
            )
            or matched["epoch"] != decision["epoch"]
            or matched["review_id"] != str(decision["review_id"])
        ):
            raise StateMismatchError("The review used for this workflow step has changed")
