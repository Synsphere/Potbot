"""Resume a bounded investigation through ordinary checked reasoning jobs."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC
from typing import Any
from uuid import UUID

from potbot.controller.checked_reasoning import CheckedReasoning
from potbot.controller.model_reasoning_results import (
    InvalidCompletedReasoningOutput,
    ReasoningFactCheckError,
)
from potbot.controller.model_route_bindings import compile_route_request
from potbot.controller.reasoning_route_choices import select_stage_routes, split_route_choices
from potbot.controller.reasoning_step_selection import workflow_identity
from potbot.controller.research_evidence import ResearchEvidence
from potbot.controller.research_workbench import ResearchWorkbench
from potbot.controller.routed_reasoning_evidence import (
    citation_selection,
    freeze_citations,
    is_citation_packet,
    matches_frozen_plan,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.model_routing import bind_route_request
from potbot.domain.model_specialization import stage_requirement, stage_specializations
from potbot.domain.operation_workbench import canonical_uuid, parse_request
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.routing_evidence import Candidate
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.models.reasoning_fact_check import fact_check
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT
from potbot.persistence.database import Database
from potbot.vibeflow import notify_event

ROLES = ("hypothesis_generator", "critic", "synthesizer")
HISTORY_LIMIT = 20
_BLOCKED = {
    "blocked": "check_blocked",
    "check_failed": "check_failed",
    "check_cancelled": "check_cancelled",
    "check_indeterminate": "check_indeterminate",
    "failed": "job_failed",
    "cancelled": "job_cancelled",
    "indeterminate": "job_indeterminate",
}


def _key(run_id: UUID, stage: int, *, retry: bool = False) -> str:
    return f"rrun-v1:{run_id}:{stage}" + (":retry" if retry else "")


def _plan(value: object) -> tuple[dict[str, Any], UUID, dict[str, Any] | None]:
    required = {"task", "constraints", "evidence", "stages"}
    fields = required | {"answer_check", "evidence_citations", "workflow_step"}
    if not isinstance(value, dict) or not required <= set(value) <= fields:
        raise InvalidInputError("Routed reasoning needs one task, evidence and its stage plan")
    try:
        raw = canonical_json(value)
        if len(raw.encode()) > 32768:
            raise ValueError
        plan: dict[str, Any] = json.loads(raw)
    except (UnicodeError, ValueError):
        raise InvalidInputError("Routed reasoning plan exceeds its JSON bounds") from None
    if "workflow_step" in plan:
        workflow_identity(plan["workflow_step"])
    if "answer_check" in plan:
        plan["answer_check"] = fact_check(plan["answer_check"])
    citations = (
        citation_selection(plan.pop("evidence_citations")) if "evidence_citations" in plan else None
    )
    stages = plan["stages"]
    if not isinstance(stages, list) or len(stages) != len(ROLES):
        raise InvalidInputError("Routed reasoning requires the three ordered roles")
    episodes = set()
    policies = set()
    for role, stage in zip(ROLES, stages, strict=True):
        if (
            not isinstance(stage, dict)
            or not {"role", "policy_id", "request"}
            <= set(stage)
            <= {"role", "policy_id", "request", "model_requirement"}
            or stage["role"] != role
        ):
            raise InvalidInputError("Stage differs from its declared reasoning role")
        requirement = stage_requirement(stage)
        if requirement is not None:
            stage["model_requirement"] = requirement.to_dict()
        policies.add(canonical_uuid(stage["policy_id"]))
        spec = parse_request(stage["request"])
        stage["request"] = spec.to_dict()
        episodes.add(spec.episode_id)
    if len(episodes) != 1 or len(policies) != len(ROLES):
        raise InvalidInputError("Stages require one shared task and distinct policies")
    return plan, episodes.pop(), citations


def _facts(plan: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    return {key: plan[key] for key in ("task", "constraints", "evidence")} | {"context": context}


class RoutedReasoning:
    """A finite, resumable hypothesis, critique and synthesis sequence."""

    def __init__(
        self,
        database: Database,
        *,
        research: ResearchWorkbench | None = None,
        qualify: Callable[..., list[Candidate]] | None = None,
    ) -> None:
        if research is not None and research.database is not database:
            raise ScopeDeniedError("Citation reader belongs to a different database")
        self.database = database
        self.qualify = qualify
        self.checked = CheckedReasoning(database)
        self.research = ResearchEvidence(research or ResearchWorkbench(database))

    @staticmethod
    def _read(
        conn: Any, actor: WorkspaceContext, run_id: UUID, *, lock_run: bool = False
    ) -> dict[str, Any]:
        if not isinstance(run_id, UUID):
            raise InvalidInputError("Routed reasoning requires a run UUID")
        row = conn.execute(
            "SELECT r.*,routed_reasoning_effective_stage(r,r.stage_index) AS effective_stage,"
            "d.id AS decision_id,d.check_job_id,d.job_id,"
            "(d.allocation_key LIKE '%%:retry') IS TRUE AS is_retry,"
            "routed_reasoning_output_limited(d) AS output_limited,"
            "(SELECT COALESCE(jsonb_agg(jsonb_build_object("
            "'stage_index',split_part(a.allocation_key,':',3)::int,'policy_id',a.policy_id,"
            "'decision_id',a.id,'check_state',c.state,'job_state',j.state,"
            "'dispatched',j.dispatched_at IS NOT NULL) ORDER BY a.created_at,a.id),'[]'::jsonb) "
            "FROM model_route_decisions a LEFT JOIN jobs c ON c.workspace_id=a.workspace_id "
            "AND c.id=a.check_job_id LEFT JOIN jobs j ON j.workspace_id=a.workspace_id AND j.id=a.job_id "
            "WHERE a.workspace_id=r.workspace_id AND a.principal_id=r.principal_id "
            "AND a.allocation_key ~ ('^rrun-v1:'||r.id::text||':[0-2](:retry)?$')) AS route_attempts,"
            "g.constraints AS operator_constraints,"
            "(e.status='running' AND e.active_contract_id=r.contract_revision_id) AS current_contract "
            "FROM routed_reasoning_runs r JOIN episodes e "
            "ON e.workspace_id=r.workspace_id AND e.id=r.episode_id "
            "LEFT JOIN model_route_decisions d ON d.workspace_id=r.workspace_id "
            "AND d.principal_id=r.principal_id "
            "AND d.policy_id::text=(routed_reasoning_effective_stage(r,r.stage_index)->>'policy_id') "
            "AND d.allocation_key=routed_reasoning_effective_key("
            "r.workspace_id,r.principal_id,r.id,r.stage_index,"
            "routed_reasoning_effective_stage(r,r.stage_index)->>'policy_id') "
            "LEFT JOIN routed_reasoning_guidance g ON g.workspace_id=r.workspace_id "
            "AND g.principal_id=r.principal_id AND g.run_id=r.id AND g.stage_index=r.stage_index "
            "WHERE r.workspace_id=%s AND r.principal_id=%s AND r.id=%s"
            + (" FOR UPDATE OF r" if lock_run else ""),
            (actor.workspace_id, actor.principal_id, run_id),
        ).fetchone()
        if row is None:
            raise ScopeDeniedError("Owned routed reasoning run is unavailable")
        return dict(row)

    def _read_owned(self, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
        with self.database.transaction(actor) as conn:
            return self._read(conn, actor, run_id)

    @staticmethod
    def _view(row: dict[str, Any]) -> dict[str, Any]:
        index = row["stage_index"]
        token_limit = None
        if row["state"] == "active":
            if row["output_limited"]:
                token_limit = "retry_exhausted" if row["is_retry"] else "retry_available"
            elif row["is_retry"]:
                token_limit = "retry_in_progress"
        return {
            "run_id": str(row["id"]),
            "state": row["state"],
            "stage_index": index,
            "phase": ROLES[index] if index < len(ROLES) else None,
            "decision_id": str(row["decision_id"]) if row["decision_id"] else None,
            "check_job_id": str(row["check_job_id"]) if row["check_job_id"] else None,
            "job_id": str(row["job_id"]) if row["job_id"] else None,
            "error_code": row["error_code"],
            "completed": row["results"],
            **({"route_attempts": row["route_attempts"]} if row.get("route_attempts") else {}),
            **(
                {"active_policy_id": row["effective_stage"]["policy_id"]}
                if row.get("effective_stage")
                else {}
            ),
            **({"token_limit": token_limit} if token_limit is not None else {}),
            **(
                {
                    "benchmark_case": {
                        "id": content_hash(row["plan"]["answer_check"]),
                        "split": "development",
                        "fact_passed": row["fact_verdict"],
                    }
                }
                if row.get("fact_verdict") is not None
                else {}
            ),
            **(
                {
                    "model_choices": {
                        role: {k: v for k, v in choice.items() if k != "fallback_requests"}
                        for role, choice in row["route_choices"]["stages"].items()
                    }
                }
                if row.get("route_choices")
                else {}
            ),
            **(
                {"step_history": row["step_history"]} if row.get("step_history") is not None else {}
            ),
            **(
                {"operator_constraints": row["operator_constraints"]}
                if row["operator_constraints"] is not None
                else {}
            ),
        }

    def inspect(self, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
        return self._view(self._read_owned(actor, run_id))

    def history(
        self, actor: WorkspaceContext, *, before: UUID | None = None, limit: int = HISTORY_LIMIT
    ) -> dict[str, Any]:
        """Read a bounded page of owned run metadata, newest creation first."""
        if type(limit) is not int or not 1 <= limit <= HISTORY_LIMIT:
            raise InvalidInputError("Invalid checked research history limit")
        if before is not None and not isinstance(before, UUID):
            raise InvalidInputError("Invalid checked research history cursor")
        scope = (actor.workspace_id, actor.principal_id)
        with self.database.transaction(actor) as conn:
            rows = conn.execute(
                "SELECT id,created_at,state,stage_index FROM routed_reasoning_runs "
                "WHERE workspace_id=%s AND principal_id=%s "
                + (
                    "AND (created_at,id) < (SELECT created_at,id FROM routed_reasoning_runs "
                    "WHERE workspace_id=%s AND principal_id=%s AND id=%s) "
                    if before is not None
                    else ""
                )
                + "ORDER BY created_at DESC,id DESC LIMIT %s",
                (*scope, *scope, before, limit + 1) if before is not None else (*scope, limit + 1),
            ).fetchall()
        items = [
            {
                "run_id": str(row["id"]),
                "created_at": row["created_at"].astimezone(UTC).isoformat(timespec="microseconds"),
                "state": row["state"],
                "stage_index": row["stage_index"],
            }
            for row in rows[:limit]
        ]
        return {
            "workspace_id": str(actor.workspace_id),
            "principal_id": str(actor.principal_id),
            "items": items,
            "next_before": items[-1]["run_id"] if len(rows) > limit else None,
        }

    def benchmark_case(self, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
        """Read the typed facts of a graded synthesis as a private development case."""
        from potbot.evaluation.checked_synthesis_bench import development_suite

        row = self._read_owned(actor, run_id)
        if row.get("fact_verdict") is None:
            raise StateMismatchError("A retained independent factual verdict is required")
        return development_suite(row["plan"]["answer_check"])

    def start(self, actor: WorkspaceContext, run_id: UUID, plan: object) -> dict[str, Any]:
        """Freeze a plan under a running task and an explicit idempotency identity."""
        from psycopg.types.json import Jsonb

        if not isinstance(run_id, UUID):
            raise InvalidInputError("Routed reasoning requires a run UUID")
        submitted, choices, choice_hash = split_route_choices(plan)
        selected, episode_id, citations = _plan(submitted)
        explicit = any("model_requirement" in stage for stage in selected["stages"])
        if ("workflow_step" in selected or explicit) and choice_hash is None:
            choice_hash = content_hash(plan)
        with self.database.transaction(actor) as conn:
            # Serialize repeated starts even before a row exists. The task and
            # route triggers retain responsibility for actual admission.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                (f"{actor.workspace_id}/routed-reasoning/{run_id}",),
            )
            prior = conn.execute(
                "SELECT plan,plan_sha256,route_choices FROM routed_reasoning_runs "
                "WHERE workspace_id=%s AND principal_id=%s AND id=%s",
                (actor.workspace_id, actor.principal_id, run_id),
            ).fetchone()
            if prior is not None:
                if prior["route_choices"] is not None:
                    matches = (
                        choice_hash == prior["route_choices"]["request_sha256"]
                        and content_hash(prior["plan"]) == prior["plan_sha256"]
                    )
                else:
                    matches = not choices and matches_frozen_plan(
                        prior["plan"], prior["plan_sha256"], selected, citations
                    )
                if not matches:
                    raise StateMismatchError("A reasoning run cannot be rebound to a new plan")
                return self._view(self._read(conn, actor, run_id))

            evidence = selected["evidence"]
            if not isinstance(evidence, list) or any(is_citation_packet(item) for item in evidence):
                raise InvalidInputError("Supply literal evidence or select its original citations")
            if citations is not None:
                if not citations["allow_hosted_disclosure"] and any(
                    stage["request"]["job_type"] == "model.generate" for stage in selected["stages"]
                ):
                    raise ScopeDeniedError("Selected citations need explicit hosted disclosure")
                selected["evidence"] = [
                    *evidence,
                    freeze_citations(conn, actor, episode_id, citations, self.research),
                ]

            selection = None
            if choices or "workflow_step" in selected or explicit:
                selection = {
                    "request_sha256": choice_hash,
                    "stages": select_stage_routes(
                        conn, actor, selected, choices, qualify=self.qualify
                    ),
                }
                if "workflow_step" in selected:
                    # Routing metadata is frozen with the original request digest, outside model input.
                    selection["workflow_step"] = selected.pop("workflow_step")
            for stage in selected["stages"]:
                policy = conn.execute(
                    "SELECT p.manifest,r.recipe FROM model_route_policies p "
                    "JOIN model_route_prompt_recipes r "
                    "ON r.workspace_id=p.workspace_id AND r.policy_id=p.id "
                    "WHERE p.workspace_id=%s AND p.principal_id=%s AND p.id=%s "
                    "AND p.manifest->>'role'=ANY(%s::text[])",
                    (
                        actor.workspace_id,
                        actor.principal_id,
                        stage["policy_id"],
                        list(stage_specializations(stage)),
                    ),
                ).fetchone()
                if policy is None:
                    raise ScopeDeniedError("Each stage requires an owned compiled reasoning policy")
                if policy["recipe"]["role"] != stage["role"]:
                    raise StateMismatchError("Stage role differs from its policy recipe")
                if stage["role"] == "synthesizer" and (
                    (policy["recipe"]["variant"] == ROLE_SCHEMA_VARIANT)
                    != ("answer_check" in selected)
                ):
                    raise StateMismatchError(
                        "Structured synthesis and its frozen answer check must be paired"
                    )
                exact, _ = compile_route_request(
                    policy["recipe"], _facts(selected, {}), stage["request"], fill=True
                )
                bind_route_request(policy["manifest"]["baseline"], exact)
            created = conn.execute(
                "INSERT INTO routed_reasoning_runs "
                "(workspace_id,id,principal_id,episode_id,contract_revision_id,plan,plan_sha256,route_choices) "
                "SELECT e.workspace_id,%s,%s,e.id,e.active_contract_id,%s,%s,%s FROM episodes e "
                "WHERE e.workspace_id=%s AND e.id=%s AND e.status='running' "
                "AND e.active_contract_id IS NOT NULL ON CONFLICT DO NOTHING RETURNING id",
                (
                    run_id,
                    actor.principal_id,
                    Jsonb(selected),
                    content_hash(selected),
                    Jsonb(selection) if selection is not None else None,
                    actor.workspace_id,
                    episode_id,
                ),
            ).fetchone()
            if created is None:
                raise ScopeDeniedError("The running task or requested run identity is unavailable")
            view = self._view(self._read(conn, actor, run_id))
        notify_event("reasoning.started")
        return view

    def guide(
        self, actor: WorkspaceContext, run_id: UUID, expected_stage: int, constraints: object
    ) -> dict[str, Any]:
        """Record operator guidance once, before allocating this successor stage."""
        from psycopg.types.json import Jsonb

        if type(expected_stage) is not int or expected_stage not in (1, 2):
            raise InvalidInputError("Guidance applies to a critique or synthesis checkpoint")
        if (
            not isinstance(constraints, list)
            or not 1 <= len(constraints) <= 4
            or any(
                not isinstance(item, str)
                or not item.isprintable()
                or item != item.strip()
                or not 1 <= len(item.encode("utf-8")) <= 256
                for item in constraints
            )
            or len(set(constraints)) != len(constraints)
        ):
            raise InvalidInputError("Supply one to four distinct bounded operator constraints")
        with self.database.transaction(actor) as conn:
            row = self._read(conn, actor, run_id, lock_run=True)
            key = (actor.workspace_id, actor.principal_id, run_id, expected_stage)
            prior = conn.execute(
                "SELECT constraints FROM routed_reasoning_guidance "
                "WHERE workspace_id=%s AND principal_id=%s AND run_id=%s AND stage_index=%s",
                key,
            ).fetchone()
            if prior is not None:
                if prior["constraints"] != constraints:
                    raise StateMismatchError("Saved guidance cannot be replaced")
            elif (
                row["state"] != "active"
                or not row["current_contract"]
                or row["stage_index"] != expected_stage
                or row["decision_id"] is not None
            ):
                raise StateMismatchError("Inspect the run before guiding an unallocated stage")
            else:
                conn.execute(
                    "INSERT INTO routed_reasoning_guidance "
                    "(workspace_id,principal_id,run_id,stage_index,constraints) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (*key, Jsonb(constraints)),
                )
            return self._view(self._read(conn, actor, run_id))

    def _verified(self, actor: WorkspaceContext, receipt: dict[str, Any]) -> dict[str, Any]:
        result = self.checked.result(actor, UUID(receipt["decision_id"]))
        if result["output_sha256"] != receipt["output_sha256"]:
            raise StateMismatchError("The original reasoning result differs from its receipt")
        return result

    def _next_facts(
        self, actor: WorkspaceContext, row: dict[str, Any], *, retry: bool = False
    ) -> dict[str, Any]:
        receipts = row["results"]
        context: dict[str, Any] = {}
        if receipts:
            hypotheses = self._verified(actor, receipts[0])["parsed"]
            context["branches"] = [
                {"node_id": f"hypothesis-{index}", **proposal}
                for index, proposal in enumerate(hypotheses, start=1)
            ]
            context["stage_outputs"] = [item["output_sha256"] for item in receipts]
        if len(receipts) == 2:
            context["critiques"] = self._verified(actor, receipts[1])["parsed"]
            if "answer_check" in row["plan"]:
                context["answer_check"] = row["plan"]["answer_check"]
                history = row.get("step_history")
                if history and (focus := history[2]["verification_focus"]) is not None:
                    context["checked_step_focus"] = focus
        if row["operator_constraints"] is not None:
            context["operator_constraints"] = row["operator_constraints"]
        if retry or row["is_retry"]:
            context["output_limit_retry"] = True
        return _facts(row["plan"], context)

    @staticmethod
    def _stage(row: dict[str, Any]) -> dict[str, Any]:
        stage: dict[str, Any] = (
            row.get("effective_stage") or row["plan"]["stages"][row["stage_index"]]
        )
        return stage

    @staticmethod
    def _choice(row: dict[str, Any]) -> dict[str, Any]:
        choice: dict[str, Any] = ((row.get("route_choices") or {}).get("stages") or {}).get(
            ROLES[row["stage_index"]], {}
        )
        return choice

    def _runtime_current(
        self, actor: WorkspaceContext, row: dict[str, Any], stage: dict[str, Any]
    ) -> bool:
        choice = self._choice(row)
        qualification = choice.get("qualification")
        if not qualification:
            return True
        pins = choice.get("runtime_pins", {})
        pin = pins.get(stage["policy_id"])
        if self.qualify is None or pin is None:
            return False
        facts = self._next_facts(actor, row)
        query = canonical_json({"role": stage["role"], **facts})
        role, level = qualification["specialization"], qualification["difficulty"]
        selected = stage["request"]["selected_models"][0]
        return any(
            candidate.granted
            and role in candidate.roles
            and (candidate.provider, candidate.name) == (selected["provider"], selected["model"])
            and route_runtime_identity(actor, candidate) == pin
            for candidate in self.qualify(actor, role, query, level)
        )

    def _try_fallback(
        self,
        actor: WorkspaceContext,
        row: dict[str, Any],
        setup_token: str,
        *,
        predispatch: bool = False,
    ) -> dict[str, Any] | None:
        # PostgreSQL independently checks the predecessor and fences old allocations.
        # Missing/unsent work is distinct from an uncertain external response.
        choice = self._choice(row)
        order = (choice.get("qualification") or {}).get("ordered_policy_ids", [])
        current = self._stage(row)
        if current["policy_id"] not in order:
            return None
        remaining = order[order.index(current["policy_id"]) + 1 :]
        if not remaining or not choice.get("fallback_requests"):
            return None
        if row.get("decision_id") is None:
            if not predispatch:
                return None
        else:
            predicate = (
                "routed_reasoning_cascade_undispatched"
                if predispatch
                else "routed_reasoning_cascade_confirmed"
            )
            with self.database.transaction(actor) as conn:
                confirmation = conn.execute(
                    f"SELECT {predicate}(d) AS confirmed "
                    "FROM model_route_decisions d WHERE workspace_id=%s AND principal_id=%s AND id=%s",
                    (actor.workspace_id, actor.principal_id, row["decision_id"]),
                ).fetchone()
            if not confirmation or confirmation["confirmed"] is not True:
                return None
        options = {item["policy_id"]: item for item in choice.get("fallback_requests", [])}
        for policy in remaining:
            if policy not in options or choice["runtime_pins"].get(policy) == choice[
                "runtime_pins"
            ].get(current["policy_id"]):
                continue
            stage = {**current, **options[policy]}
            if not self._runtime_current(actor, row, stage):
                continue
            self._begin(actor, row, setup_token, retry=False, stage=stage)
            return self.inspect(actor, row["id"])
        return None

    def _begin(
        self,
        actor: WorkspaceContext,
        row: dict[str, Any],
        setup_token: str,
        *,
        retry: bool,
        stage: dict[str, Any] | None = None,
    ) -> None:
        stage_index = row["stage_index"]
        stage = stage or self._stage(row)
        if not self._runtime_current(actor, row, stage):
            raise StateMismatchError("The qualifying runtime is no longer current")

        self.checked.begin(
            actor,
            UUID(stage["policy_id"]),
            _key(row["id"], stage_index, retry=retry),
            role=stage["role"],
            request=stage["request"],
            facts=self._next_facts(actor, {**row, "is_retry": retry}, retry=retry),
            setup_token=setup_token,
        )

    def _check_facts(self, actor: WorkspaceContext, row: dict[str, Any], decision_id: UUID) -> None:
        facts = self._next_facts(actor, row)
        with self.database.transaction(actor) as conn:
            retained = conn.execute(
                "SELECT facts FROM model_route_compiled_prompts "
                "WHERE workspace_id=%s AND principal_id=%s AND decision_id=%s",
                (actor.workspace_id, actor.principal_id, decision_id),
            ).fetchone()
        if retained is None or canonical_json(retained["facts"]) != canonical_json(facts):
            raise StateMismatchError("Compiled facts differ from the investigation checkpoint")

    def _close(self, actor: WorkspaceContext, row: dict[str, Any], error: str) -> dict[str, Any]:
        with self.database.transaction(actor) as conn:
            update = conn.execute(
                "UPDATE routed_reasoning_runs SET state='blocked',error_code=%s "
                "WHERE workspace_id=%s AND principal_id=%s AND id=%s "
                "AND state='active' AND stage_index=%s "
                "AND routed_reasoning_effective_key(workspace_id,principal_id,id,stage_index,"
                "routed_reasoning_effective_stage(routed_reasoning_runs,stage_index)->>'policy_id')=%s "
                "AND routed_reasoning_effective_stage(routed_reasoning_runs,stage_index)->>'policy_id'=%s",
                (
                    error,
                    actor.workspace_id,
                    actor.principal_id,
                    row["id"],
                    row["stage_index"],
                    _key(row["id"], row["stage_index"], retry=row["is_retry"]),
                    self._stage(row)["policy_id"],
                ),
            )
            view = self._view(self._read(conn, actor, row["id"]))
        if update.rowcount == 1:
            notify_event("reasoning.blocked")
        return view

    def _adopt(
        self, actor: WorkspaceContext, row: dict[str, Any], answer: dict[str, Any]
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        receipt = {"decision_id": answer["decision_id"], "output_sha256": answer["output_sha256"]}
        next_stage = row["stage_index"] + 1
        with self.database.transaction(actor) as conn:
            update = conn.execute(
                "UPDATE routed_reasoning_runs SET results=results||%s,stage_index=%s,state=%s "
                "WHERE workspace_id=%s AND principal_id=%s AND id=%s "
                "AND state='active' AND stage_index=%s",
                (
                    Jsonb([receipt]),
                    next_stage,
                    "completed" if next_stage == len(ROLES) else "active",
                    actor.workspace_id,
                    actor.principal_id,
                    row["id"],
                    row["stage_index"],
                ),
            )
            view = self._view(self._read(conn, actor, row["id"]))
        # A concurrent caller can read the winner's completed row. Only the
        # writer of the final stage may publish, after its transaction commits.
        if update.rowcount == 1 and next_stage == len(ROLES):
            notify_event("reasoning.completed")
        return view

    def advance(
        self,
        actor: WorkspaceContext,
        run_id: UUID,
        *,
        setup_token: str,
        expected_stage: int | None = None,
    ) -> dict[str, Any]:
        """Take one queue/checkpoint step. External work remains with the job worker."""
        if expected_stage is not None and (
            type(expected_stage) is not int or not 0 <= expected_stage < len(ROLES)
        ):
            raise InvalidInputError("Invalid expected checked reasoning stage")
        row = self._read_owned(actor, run_id)
        if row["state"] != "active":
            return self._view(row)
        stage_index = row["stage_index"]
        if expected_stage is not None and stage_index != expected_stage:
            raise StateMismatchError("The reasoning stage changed; inspect before advancing")
        if not row["current_contract"]:
            return self._close(actor, row, "contract_changed")
        try:
            decision_id = row["decision_id"]
            status = self.checked.status(actor, decision_id) if decision_id else None
            if status is None or status["state"] == "allocated":
                if not self._runtime_current(actor, row, self._stage(row)):
                    fallback = self._try_fallback(actor, row, setup_token, predispatch=True)
                    return (
                        fallback
                        if fallback is not None
                        else self._close(actor, row, "route_unavailable")
                    )
                self._begin(actor, row, setup_token, retry=row["is_retry"])
            elif status["state"] == "checked" and decision_id is not None:
                self._check_facts(actor, row, decision_id)
                if not self._runtime_current(actor, row, self._stage(row)):
                    fallback = self._try_fallback(actor, row, setup_token, predispatch=True)
                    return (
                        fallback
                        if fallback is not None
                        else self._close(actor, row, "route_unavailable")
                    )
                self.checked.launch(actor, decision_id, setup_token=setup_token)
            elif status["state"] == "succeeded" and decision_id is not None:
                try:
                    self._check_facts(actor, row, decision_id)
                    answer = self.checked.result(actor, decision_id)
                except ReasoningFactCheckError:
                    fallback = self._try_fallback(actor, row, setup_token)
                    return (
                        fallback
                        if fallback is not None
                        else self._close(actor, row, "answer_check_failed")
                    )
                except InvalidCompletedReasoningOutput:
                    fallback = self._try_fallback(actor, row, setup_token)
                    return (
                        fallback
                        if fallback is not None
                        else self._close(actor, row, "invalid_result")
                    )
                except (InvalidInputError, StateMismatchError, ScopeDeniedError):
                    return self._close(actor, row, "invalid_result")
                return self._adopt(actor, row, answer)
            elif status["state"] in _BLOCKED:
                if status["state"] == "failed":
                    current = self._read_owned(actor, run_id)
                    if (
                        current["state"] != "active"
                        or current["stage_index"] != stage_index
                        or current["decision_id"] != decision_id
                    ):
                        return self._view(current)
                    if current["output_limited"]:
                        fallback = self._try_fallback(actor, current, setup_token)
                        if fallback is not None:
                            return fallback
                        if current["is_retry"]:
                            return self._view(current)
                        self._begin(actor, current, setup_token, retry=True)
                        return self.inspect(actor, run_id)
                if status["state"] in {"failed", "blocked", "check_failed"}:
                    fallback = self._try_fallback(actor, row, setup_token, predispatch=True)
                    if fallback is not None:
                        return fallback
                return self._close(actor, row, _BLOCKED[status["state"]])
        except (InvalidInputError, RevisionConflictError, ScopeDeniedError, StateMismatchError):
            # Reconcile a concurrent advance or interrupt against durable state.
            # Reuse the settled result of a concurrent advance at this checkpoint.
            current = self._read_owned(actor, run_id)
            if current["state"] != "active" or any(
                current[field] != row[field]
                for field in (
                    "stage_index",
                    "decision_id",
                    "check_job_id",
                    "job_id",
                    "operator_constraints",
                )
            ):
                return self._view(current)
            return self._close(
                actor,
                row,
                "route_unavailable" if current["current_contract"] else "contract_changed",
            )
        return self.inspect(actor, run_id)

    def interrupt(self, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
        """Commit the run fence before asking the existing queue to cancel."""
        with self.database.transaction(actor) as conn:
            self._read(conn, actor, run_id)
            update = conn.execute(
                "UPDATE routed_reasoning_runs SET state='interrupted' "
                "WHERE workspace_id=%s AND principal_id=%s AND id=%s AND state='active'",
                (actor.workspace_id, actor.principal_id, run_id),
            )
            row = self._read(conn, actor, run_id)
        if update.rowcount == 1:
            notify_event("reasoning.interrupted")
        if row["state"] == "interrupted":
            for job_id in (row["check_job_id"], row["job_id"]):
                if job_id is not None:
                    self.checked.jobs.cancel(actor, job_id, f"routed-reasoning-cancel:{job_id}")
        return self.inspect(actor, run_id)

    def result(self, actor: WorkspaceContext, run_id: UUID) -> dict[str, Any]:
        row = self._read_owned(actor, run_id)
        if row["state"] != "completed":
            raise StateMismatchError("A confirmed completed routed reasoning run is required")
        return self._verified(actor, row["results"][-1])
