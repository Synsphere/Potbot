"""Recheck Home prepared-facts routes using retained outcome history."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.controller.model_route_bindings import worker_admission_identity
from potbot.controller.reasoning_step_selection import TaskGrade, recent_grades, step_scope
from potbot.credentials import resolve_postgres_dsn
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.operation_workbench import canonical_uuid, operation_id
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.evaluation.agentic_ollama_transport import expected_manifest
from potbot.evaluation.checked_synthesis_bench import QWEN_WORKFLOW_PREPARED, case_facts
from potbot.models.envelopes import strict_json
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.prompt_compiler import CHECKED_FACTS_PREPARED
from potbot.models.providers.contracts import OLLAMA_CPU_ORIGIN
from potbot.models.providers.ollama_cpu import DEFAULT_SEED, DEFAULT_TEMPERATURE
from potbot.persistence.database import Database, idempotent_command
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import JobLease, Outbox, enqueue_job
from potbot.tools.remote_release_material import read_regular
from scripts import benchmark_agentic_models as benchmark
from scripts import benchmark_agentic_repeats as repeats

_SYNTHESIS = 2
_MIB = 1 << 20
_MAX_ATTEMPTS = 24
_POLL_SECONDS = 30


@dataclass(frozen=True, slots=True)
class Registration:
    anchor_run_id: UUID
    policy_review_id: UUID
    policy_epoch: int
    directory: Path
    schedule_sha256: str
    minimum_available_ram_mib: int
    allow_held_route_recheck: bool = False


def read_registrations(path: Path) -> tuple[Registration, ...]:
    limit = 8192
    value = strict_json(read_regular(path, limit), max_output_bytes=limit)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "checks"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["checks"], list)
        or not 1 <= len(value["checks"]) <= 4
    ):
        raise InvalidInputError("Home re-benchmarking requires one to four approved checks")
    optional = {"allow_held_route_recheck"}
    required = set(Registration.__dataclass_fields__) - optional
    result: list[Registration] = []
    for row in value["checks"]:
        if (
            not isinstance(row, dict)
            or set(row) - optional != required
            or type(row.get("allow_held_route_recheck", False)) is not bool
            or not isinstance(row["directory"], str)
            or not Path(row["directory"]).is_absolute()
            or type(row["policy_epoch"]) is not int
            or not 1 <= row["policy_epoch"] < 2**63
            or type(row["minimum_available_ram_mib"]) is not int
            or not 512 <= row["minimum_available_ram_mib"] <= 1_048_576
        ):
            raise InvalidInputError("Invalid Home re-benchmark registration")
        result.append(
            Registration(
                canonical_uuid(row["anchor_run_id"]),
                canonical_uuid(row["policy_review_id"]),
                row["policy_epoch"],
                Path(row["directory"]),
                operation_id(row["schedule_sha256"]),
                row["minimum_available_ram_mib"],
                row.get("allow_held_route_recheck", False),
            )
        )
    if len({item.directory for item in result}) != len(result):
        raise InvalidInputError("Each Home re-benchmark check needs its own repeat plan")
    return tuple(result)


def _available_ram_bytes() -> int:
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("size", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("total_physical", ctypes.c_uint64),
                ("available_physical", ctypes.c_uint64),
                ("remaining_fields", ctypes.c_uint64 * 5),
            ]

        status = MemoryStatus()
        status.size = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.available_physical)
        return 0
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        return max(pages, 0) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, AttributeError):
        return 0


def _idle(conn: Any, actor: WorkspaceContext) -> bool:
    row = conn.execute(
        """SELECT NOT EXISTS (SELECT 1 FROM jobs WHERE workspace_id=%s
                AND state IN ('queued','running','cancelling'))
            AND NOT EXISTS (SELECT 1 FROM routed_reasoning_runs r
                JOIN episodes e ON (e.workspace_id,e.id)=(r.workspace_id,r.episode_id)
                WHERE r.workspace_id=%s AND r.state='active' AND e.status='running'
                AND e.active_contract_id=r.contract_revision_id
                AND NOT EXISTS (SELECT 1 FROM model_route_decisions retry
                    WHERE (retry.workspace_id,retry.principal_id)=(r.workspace_id,r.principal_id)
                    AND retry.policy_id::text=r.plan->'stages'->r.stage_index->>'policy_id'
                    AND retry.allocation_key=routed_reasoning_attempt_key(r.id,r.stage_index,true)
                    AND routed_reasoning_output_limited(retry))) AS idle""",
        (actor.workspace_id, actor.workspace_id),
    ).fetchone()
    return bool(row["idle"])


def _has_schema(conn: Any) -> bool:
    row = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_policy "
        "WHERE polrelid=pg_catalog.to_regclass('outbox_jobs') "
        "AND polname='home_rebenchmark_job_owner') "
        "AND pg_catalog.to_regprocedure('routed_reasoning_attempt_key(uuid,integer,boolean)') "
        "IS NOT NULL AS ready"
    ).fetchone()
    return bool(row["ready"])


def _request(db: Database, actor: WorkspaceContext, key: str, details: dict[str, Any]) -> str:
    with db.transaction(actor) as conn:

        def publish() -> dict[str, str]:
            event = append_event(
                conn,
                actor,
                "home_rebenchmark_requested",
                details=details,
                producer_id=str(actor.principal_id),
            )
            job = enqueue_job(
                conn, actor, job_key=key, job_type=key, event_id=event["id"], max_attempts=1
            )
            return {"job_id": str(job["id"])}

        request = idempotent_command(
            conn, actor, "home_rebenchmark_requested", key, details, publish
        )
    return str(request["job_id"])


def _latest_failures(grades: Sequence[TaskGrade]) -> tuple[TaskGrade, ...]:
    distinct: dict[str, TaskGrade] = {}
    for grade in grades:
        distinct.setdefault(grade.workload_sha256, grade)
        if len(distinct) == 2:
            return (
                tuple(distinct.values()) if not any(row.passed for row in distinct.values()) else ()
            )
    return ()


def _route(conn: Any, actor: WorkspaceContext, check: Registration) -> dict[str, Any] | None:
    route: dict[str, Any] | None = conn.execute(
        """SELECT r.episode_id,r.plan,r.route_choices->'workflow_step' AS workflow_step,
                  p.id AS policy_id,p.manifest,pr.recipe,live.id IS NULL AS held
           FROM routed_reasoning_runs r JOIN model_route_policies p
             ON (p.workspace_id,p.principal_id)=(r.workspace_id,r.principal_id)
             AND p.id::text=r.plan->'stages'->2->>'policy_id'
           JOIN model_route_prompt_recipes pr ON (pr.workspace_id,pr.policy_id)=(p.workspace_id,p.id)
           CROSS JOIN LATERAL (
             SELECT id,accepted,valid_until FROM model_route_reviews
             WHERE (workspace_id,policy_id)=(p.workspace_id,p.id)
             ORDER BY revision DESC LIMIT 1
           ) reviewed
           CROSS JOIN LATERAL (SELECT model_route_current(p.workspace_id,p.id) AS id) live
           WHERE r.workspace_id=%s AND r.principal_id=%s AND r.id=%s AND r.state='completed'
             AND r.fact_verdict IS TRUE AND r.route_choices ? 'workflow_step'
             AND pr.recipe->>'role'='synthesizer' AND pr.recipe->>'context_profile'=%s
             AND p.stage='shadow' AND p.epoch=%s AND reviewed.id=%s
             AND (live.id=reviewed.id OR (
               %s AND live.id IS NULL AND reviewed.accepted AND reviewed.valid_until>clock_timestamp()
               AND EXISTS (SELECT 1 FROM model_route_outcome_reviews v
                   WHERE (v.workspace_id,v.policy_id)=(p.workspace_id,p.id)
                   AND v.verdict='regression')
               AND EXISTS (SELECT 1 FROM model_route_decisions d
                   WHERE (d.workspace_id,d.principal_id,d.episode_id,d.contract_revision_id)
                       =(r.workspace_id,r.principal_id,r.episode_id,r.contract_revision_id)
                   AND d.id::text=r.results->2->>'decision_id' AND d.policy_id=p.id
                   AND d.epoch=p.epoch AND d.review_id=reviewed.id)
             ))""",
        (
            actor.workspace_id,
            actor.principal_id,
            check.anchor_run_id,
            CHECKED_FACTS_PREPARED,
            check.policy_epoch,
            check.policy_review_id,
            check.allow_held_route_recheck,
        ),
    ).fetchone()
    return route


def _held_regression(
    conn: Any,
    actor: WorkspaceContext,
    check: Registration,
    route: dict[str, Any],
    scope: dict[str, Any],
) -> dict[str, Any] | None:
    """Find an independently reviewed synthesis outcome comparable to the passing anchor."""
    rows = conn.execute(
        """SELECT h.plan,h.route_choices->'workflow_step' AS workflow_step,
                  v.id AS outcome_review_id,d.id AS decision_id
           FROM model_route_outcome_reviews v JOIN model_route_decisions d
             ON (d.workspace_id,d.id,d.policy_id)=(v.workspace_id,v.decision_id,v.policy_id)
           JOIN routed_reasoning_runs h
             ON (h.workspace_id,h.principal_id,h.episode_id,h.contract_revision_id)
                =(d.workspace_id,d.principal_id,d.episode_id,d.contract_revision_id)
             AND d.allocation_key IN (routed_reasoning_attempt_key(h.id,2,false),
                                      routed_reasoning_attempt_key(h.id,2,true))
             AND h.plan->'stages'->2->>'policy_id'=d.policy_id::text
           JOIN episodes e ON (e.workspace_id,e.id)=(h.workspace_id,h.episode_id)
           JOIN episodes anchor ON (anchor.workspace_id,anchor.repository_id)
                                  =(e.workspace_id,e.repository_id) AND anchor.id=%s
           JOIN model_route_compiled_prompts c
             ON (c.workspace_id,c.principal_id,c.decision_id)=(d.workspace_id,d.principal_id,d.id)
           WHERE v.workspace_id=%s AND v.policy_id=%s AND v.verdict='regression'
             AND d.principal_id=%s AND d.epoch=%s AND d.review_id=%s
             AND (h.state IN ('completed','blocked','interrupted') OR (
                 h.state='active' AND h.stage_index=2
                 AND d.allocation_key=routed_reasoning_attempt_key(h.id,2,true)
                 AND routed_reasoning_output_limited(d)
             ))
             AND h.route_choices ? 'workflow_step'
             AND NOT (c.facts->'context' ? 'operator_constraints')
           ORDER BY v.created_at DESC,v.id DESC LIMIT 32""",
        (
            route["episode_id"],
            actor.workspace_id,
            route["policy_id"],
            actor.principal_id,
            check.policy_epoch,
            check.policy_review_id,
        ),
    ).fetchall()
    for row in rows:
        try:
            old_scope = step_scope(
                row["plan"] | {"workflow_step": row["workflow_step"]}, _SYNTHESIS
            )
        except InvalidInputError:
            continue
        if old_scope == scope:
            return row
    return None


def _check_matrix(
    plan: dict[str, Any], binding: Registration, route: dict[str, Any], policy: HostedPolicy
) -> None:
    if (
        plan["allow_paid"]
        or any(plan["budget"].values())
        or set(plan["inputs"]) != {"suite", "models", "experiment_plan"}
        or plan["matrix"]["possible_hosted_calls"]
        or plan["matrix"]["matrix_attempts"] > _MAX_ATTEMPTS
        or QWEN_WORKFLOW_PREPARED not in plan["settings"]["variants"].split(",")
    ):
        raise InvalidInputError("Home re-benchmarking requires a bounded local prepared-facts plan")
    suite = RoleSuite.from_dict(benchmark._read(binding.directory / "inputs/suite.json"))
    check_kind = route["plan"]["answer_check"]["kind"]
    if any(
        case.split != "development" or case_facts(case)["kind"] != check_kind
        for case in suite.cases
    ):
        raise InvalidInputError("Use a development suite for the same Home facts check")
    targets = benchmark._targets(binding.directory / "inputs/models.json")
    target = route["manifest"]["baseline"]
    model = route["recipe"]["model"]
    limits = route["plan"]["stages"][_SYNTHESIS]["request"]["input"]
    if (
        target["executor"]["job_type"] != "model.generate"
        or target["executor"]["selected_models"]
        != [{"provider": "ollama", "role": "reasoning", "model": model}]
        or target["runtime_identity_sha256"]
        != worker_admission_identity(target, {"policySha256": policy.fingerprint})
        or limits.get("seed") not in (None, DEFAULT_SEED)
        or limits.get("temperature") not in (None, DEFAULT_TEMPERATURE)
        or limits.get("top_p") is not None
        or model not in {row.model for row in targets}
    ):
        raise InvalidInputError("The comparison must include the admitted Home route")
    for row in targets:
        if (
            row.backend != "loopback_ollama_v1"
            or row.base_url != OLLAMA_CPU_ORIGIN + "/api"
            or row.roles != ("synthesis",)
            or row.max_output_tokens != limits["max_output_tokens"]
            or expected_manifest(row.revision)
            != policy.rule("ollama", row.model, "reasoning").ollama_manifest_sha256
        ):
            raise InvalidInputError("The comparison target differs from Home's local model policy")


def run_once(
    db: Database,
    actor: WorkspaceContext,
    check: Registration,
    provider_policy: Path,
    *,
    now: datetime | None = None,
    still_configured: Callable[[], bool] = lambda: True,
) -> dict[str, Any]:
    outbox = Outbox(db)
    lease: JobLease | None = None
    reason = "insufficient_evidence"
    provider_pin: str | None = None
    held_route = False

    def capacity() -> bool:
        return (
            _available_ram_bytes() >= check.minimum_available_ram_mib * _MIB
            and shutil.disk_usage(check.directory).free >= 64 * _MIB
        )

    def before_claim(plan: dict[str, Any]) -> bool:
        nonlocal lease, reason, provider_pin, held_route
        if not still_configured():
            reason = "disabled"
            return False
        if not capacity():
            reason = "resource_reserve"
            return False
        with db.transaction(actor) as conn:
            if not _has_schema(conn):
                reason = "schema_unavailable"
                return False
            route = _route(conn, actor, check)
            if route is None:
                reason = "route_unavailable"
                return False
            if not _idle(conn, actor):
                reason = "foreground_work"
                return False
            scope = step_scope(
                route["plan"] | {"workflow_step": route["workflow_step"]}, _SYNTHESIS
            )
            policy_id = str(route["policy_id"])
            held_route = route["held"]
            regression = None
            if held_route:
                regression = _held_regression(conn, actor, check, route, scope)
                if regression is None:
                    return False
                decision_ids = [str(regression["decision_id"])]
            else:
                grades = recent_grades(
                    conn,
                    actor,
                    route["episode_id"],
                    _SYNTHESIS,
                    scope,
                    [policy_id],
                    include_current_episode=True,
                )
                failures = _latest_failures(grades[policy_id])
                if not failures:
                    return False
                decision_ids = sorted(str(row.decision_id) for row in failures)
        policy = HostedPolicy.read(provider_policy)
        _check_matrix(plan, check, route, policy)
        provider_pin = policy.fingerprint
        details = {
            "anchor_run_id": str(check.anchor_run_id),
            "policy_id": policy_id,
            "policy_epoch": check.policy_epoch,
            "review_id": str(check.policy_review_id),
            "step_scope_sha256": content_hash(scope),
            "decision_ids": decision_ids,
            "schedule_sha256": check.schedule_sha256,
        }
        if regression is not None:
            details.update(
                trigger="independent_regression",
                outcome_review_id=str(regression["outcome_review_id"]),
            )
        key = "home-rebenchmark:" + content_hash([str(actor.principal_id), details])
        request_id = _request(db, actor, key, details)
        lease = outbox.claim(actor, "home-rebenchmark", lease_seconds=3600, job_type=key)
        reason = "already_requested"
        return lease is not None and str(lease.job_id) == request_id

    def attempt_allowed() -> bool:
        if (
            not still_configured()
            or not capacity()
            or HostedPolicy.read(provider_policy).fingerprint != provider_pin
        ):
            return False
        with db.transaction(actor) as conn:
            route = _route(conn, actor, check)
            return route is not None and route["held"] == held_route and _idle(conn, actor)

    receipt = repeats.tick(
        check.directory,
        check.schedule_sha256,
        now=now,
        before_claim=before_claim,
        attempt_allowed=attempt_allowed,
    )
    if receipt["status"] == "deferred":
        return {"status": reason}
    if lease is not None:
        with db.transaction(actor) as conn:
            outbox._locked(conn, actor, lease)
            event = append_event(
                conn,
                actor,
                "home_rebenchmark_finished",
                causation_id=lease.event_id,
                producer_id=str(actor.principal_id),
                details={
                    **receipt,
                    "schedule_sha256": check.schedule_sha256,
                    "advisory_only": True,
                    "operator_review_required": True,
                },
            )
            outbox._complete(conn, actor, lease, None, event_id=event["id"])
    return receipt


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True, type=UUID)
    parser.add_argument("--principal-id", required=True, type=UUID)
    parser.add_argument("--schema", default="potbot")
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--provider-policy", required=True, type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    actor = WorkspaceContext(args.workspace_id, args.principal_id)
    previous: dict[str, str] = {}

    def report(key: str, value: dict[str, Any]) -> None:
        state = str(value["status"])
        if state != previous.get(key) or value.get("run_id"):
            print(json.dumps({"schedule": key, **value}, sort_keys=True), flush=True)
        previous[key] = state

    def configured(check: Registration) -> bool:
        try:
            return check in read_registrations(args.profile)
        except (DomainError, OSError, TypeError, ValueError):
            return False

    while True:
        try:
            checks = read_registrations(args.profile)
            db = Database(resolve_postgres_dsn(interactive=False), args.schema)
        except FileNotFoundError:
            report("configuration", {"status": "disabled"})
        except (DomainError, OSError, TypeError, ValueError):
            report("configuration", {"status": "unavailable"})
        else:
            active = {check.schedule_sha256 for check in checks} | {"configuration"}
            previous = {key: value for key, value in previous.items() if key in active}
            for check in checks:
                try:
                    result = run_once(
                        db,
                        actor,
                        check,
                        args.provider_policy,
                        still_configured=partial(configured, check),
                    )
                except (DomainError, OSError, TypeError, ValueError, KeyError):
                    result = {"status": "held_for_operator"}
                report(check.schedule_sha256, result)
        if args.once:
            return 0
        time.sleep(_POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
