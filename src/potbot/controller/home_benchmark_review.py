"""Read advisory rechecks from the owning principal's PostgreSQL event stream."""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.benchmark_review import REVIEW_LIMIT, BenchmarkReview
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database


def _review(row: dict[str, Any], principal: str) -> BenchmarkReview:
    request = row["request"]
    if row["job_key"] != "home-rebenchmark:" + content_hash([principal, request]):
        raise ValueError
    decisions = request["decision_ids"]
    if not isinstance(decisions, list) or len(set(decisions)) != len(decisions):
        raise ValueError
    for identity in decisions:
        if (
            not isinstance(identity, str)
            or str(UUID(identity)) != identity
            or not UUID(identity).int
        ):
            raise ValueError
    trigger = request.get("trigger", "distinct_failures")
    if trigger == "independent_regression":
        if not UUID(str(request["outcome_review_id"])).int:
            raise ValueError
    elif "trigger" in request or "outcome_review_id" in request:
        raise ValueError
    review = BenchmarkReview(
        request_id=str(row["id"]),
        requested_at=row["recorded_at"].isoformat(),
        anchor_run_id=request["anchor_run_id"],
        policy_id=request["policy_id"],
        policy_epoch=request["policy_epoch"],
        model=row["model"],
        schedule_sha256=request["schedule_sha256"],
        trigger=trigger,
        decision_count=len(decisions),
        status="unavailable",
    )
    receipt = row["receipt"]
    if row["job_state"] != "completed":
        return replace(review, status=row["job_state"]) if receipt is None else review
    if (
        not isinstance(receipt, dict)
        or receipt.get("schedule_sha256") != review.schedule_sha256
        or receipt.get("advisory_only") is not True
        or receipt.get("operator_review_required") is not True
        or receipt.get("status") not in ("held", "completed", "missed")
    ):
        return review
    try:
        return replace(
            review,
            status=receipt["status"],
            run_id=receipt.get("run_id"),
            report_sha256=receipt.get("report_sha256"),
            slot=receipt["slot"],
            claims=receipt["claims"],
            reserved_paid_call_ceiling=receipt["reserved_paid_call_ceiling"],
            reserved_cost_ceiling_microunits=receipt["reserved_cost_ceiling_microunits"],
        )
    except (KeyError, ValueError, TypeError):
        return review


def benchmark_reviews(database: Database, actor: WorkspaceContext) -> dict[str, Any]:
    principal = str(actor.principal_id)
    with database.transaction(actor) as conn:
        rows = conn.execute(
            """SELECT q.id, q.recorded_at, q.details AS request, j.job_key,
                      j.status AS job_state, f.details AS receipt,
                      p.manifest #>> '{baseline,executor,selected_models,0,model}' AS model
               FROM evidence_events q
               JOIN outbox_jobs j ON (j.workspace_id,j.event_id)=(q.workspace_id,q.id)
                 AND j.job_type=j.job_key AND j.job_type LIKE 'home-rebenchmark:%%'
               LEFT JOIN evidence_events f
                 ON (f.workspace_id,f.id)=(j.workspace_id,j.completion_event_id)
                 AND f.causation_id=q.id AND f.producer_id=q.producer_id
                 AND f.producer_kind='controller' AND f.event_type='home_rebenchmark_finished'
               LEFT JOIN model_route_policies p ON p.workspace_id=q.workspace_id
                 AND p.principal_id=%s AND p.id::text=q.details->>'policy_id'
                 AND p.epoch::text=q.details->>'policy_epoch'
               WHERE q.workspace_id=%s AND q.producer_id=%s AND q.producer_kind='controller'
                 AND q.event_type='home_rebenchmark_requested'
               ORDER BY q.recorded_at DESC,q.id DESC LIMIT %s""",
            (actor.principal_id, actor.workspace_id, principal, REVIEW_LIMIT),
        ).fetchall()
    items = []
    omitted = 0
    for row in rows:
        try:
            items.append(asdict(_review(row, principal)))
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            omitted += 1
    return {
        "workspace_id": str(actor.workspace_id),
        "principal_id": principal,
        "items": items,
        "omitted": omitted,
    }
