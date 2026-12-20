"""Explicit workflow promotion inside a reviewed, expiring model canary."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.context.service import native_skill_setup_token
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.operation_workbench import operation_id
from potbot.domain.serialization import content_hash
from potbot.memory.workflow_admission import WorkflowMemoryService, _lock_workflow, _workflow_value
from potbot.memory.workflow_applicability import (
    WorkflowApplicabilityService,
    _accepted,
    _checked,
    _item_repo,
    _lock,
    _lock_item,
    _signed,
    _target,
)
from potbot.memory.workflow_guards import PIN_NAMES, target_key
from potbot.memory.workflow_validity import memory_instant

if TYPE_CHECKING:
    from potbot.persistence.artifacts import ArtifactStore
    from potbot.persistence.database import Database

_ROUTE_PINS = ("baseline_epoch", "candidate_epoch", "baseline_review_id", "candidate_review_id")


@dataclass(frozen=True, slots=True)
class WorkflowRoute:
    """The operator's exact preconditions, including the evaluation plan and post-trial cap."""

    item_id: UUID
    revision_id: UUID
    target: str
    assessment_sha256: str
    step_id: str
    baseline_epoch: int
    candidate_epoch: int
    baseline_review_id: UUID
    candidate_review_id: UUID
    evaluator_revision: str
    max_promoted_allocations: int

    def contract(self) -> dict[str, Any]:
        target_key(self.target)
        operation_id(self.assessment_sha256)
        if (
            not all(
                isinstance(value, UUID)
                for value in (
                    self.item_id,
                    self.revision_id,
                    self.baseline_review_id,
                    self.candidate_review_id,
                )
            )
            or not all(
                type(value) is int and value > 0
                for value in (self.baseline_epoch, self.candidate_epoch)
            )
            or not all(
                isinstance(value, str)
                and value.isprintable()
                and value == value.strip()
                and 1 <= len(value.encode()) <= 128
                for value in (self.step_id, self.evaluator_revision)
            )
            or type(self.max_promoted_allocations) is not int
            or not 1 <= self.max_promoted_allocations <= 100
        ):
            raise InvalidInputError(
                "Workflow rollout needs exact revisions, a step, an evaluator and a bounded promotion"
            )
        return {k: str(v) if isinstance(v, UUID) else v for k, v in asdict(self).items()}


def _scope(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "workspace_id": str(c["workspace_id"]),
        "principal_id": str(c["principal_id"]),
        "canary_id": str(c["id"]),
    }


def _window(c: dict[str, Any]) -> dict[str, Any]:
    return {
        **_scope(c),
        "kind": "workflow-route/v1",
        "baseline_id": str(c["baseline_id"]),
        "candidate_id": str(c["candidate_id"]),
        "sample_bps": c["sample_bps"],
        "max_candidate_allocations": c["max_candidate_allocations"],
        "valid_until": c["valid_until"].astimezone(UTC).isoformat(),
    }


def _binding(conn: Any, c: dict[str, Any]) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workflow_route_bindings WHERE workspace_id=%s AND canary_id=%s",
        (c["workspace_id"], c["id"]),
    ).fetchone()
    return dict(row) if row else None


def _promotion(conn: Any, c: dict[str, Any], digest: str, token: str) -> str | None:
    row = conn.execute(
        "SELECT * FROM workflow_route_promotions WHERE workspace_id=%s AND canary_id=%s",
        (c["workspace_id"], c["id"]),
    ).fetchone()
    if row is None:
        return None
    _checked(row, token, {**_scope(c), "kind": "workflow-promotion/v1", "binding_sha256": digest})
    return str(row["digest"])


def _lock_routes(conn: Any, c: dict[str, Any]) -> None:
    for key in ("candidate_id", "baseline_id"):
        conn.execute("SELECT model_route_lock(%s,%s)", (c["workspace_id"], c[key]))


def _current(conn: Any, c: dict[str, Any]) -> bool:
    return bool(
        conn.execute(
            "SELECT model_route_canary_current(c) AS current FROM model_route_canaries c WHERE workspace_id=%s AND id=%s",
            (c["workspace_id"], c["id"]),
        ).fetchone()["current"]
    )


class WorkflowRollout:
    """Coordinate route and memory checks in the caller's allocation or dispatch transaction."""

    def __init__(self, database: Database, artifacts: ArtifactStore | None) -> None:
        self.memory = WorkflowMemoryService(
            database, artifacts=artifacts, setup_token=native_skill_setup_token
        )

    def _evidence(
        self,
        conn: Any,
        actor: WorkspaceContext,
        c: dict[str, Any],
        contract: dict[str, Any],
        token: str,
    ) -> dict[str, Any]:
        if any(
            contract[key] != (str(c[key]) if isinstance(c[key], UUID) else c[key])
            for key in _ROUTE_PINS
        ):
            raise StateMismatchError("Workflow route policy epoch or independent review changed")
        item = UUID(contract["item_id"])
        target = contract["target"]
        repo = _item_repo(conn, actor, item)
        _lock(conn, actor, repo)
        _lock_item(conn, item)
        head, proposal = _accepted(conn, actor, item, token)
        if str(head["revision_id"]) != contract["revision_id"]:
            raise StateMismatchError("Workflow route requires the current accepted revision")
        observed = _target(conn, actor, repo, target, token)
        assessment = WorkflowApplicabilityService._assess_locked(
            conn, actor, repo, item, target, token, head, assess=False, observed=observed
        )
        if (
            observed is None
            or assessment["status"] != "applicable"
            or assessment["cache_sha256"] != contract["assessment_sha256"]
        ):
            raise StateMismatchError("Workflow route requires a current applicable assessment")
        review, validity = _workflow_value(proposal)
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        if validity.contains(now) != "applies" or (
            validity.valid_until != "open"
            and memory_instant(validity.valid_until) < c["valid_until"]
        ):
            raise StateMismatchError("Workflow validity must cover the whole rollout window")
        graph = UUID(proposal["workflow_graph_id"])
        _lock_workflow(conn, actor, graph, repo)
        if (
            not any(row["node_id"] == contract["step_id"] for row in review["steps"])
            or self.memory.workflows.review_reuse(actor, graph) != review
        ):
            raise StateMismatchError("Workflow step or verified source evidence changed")
        # Freeze watched facts and every target pin even for a general procedure.
        # Comparing only values would let a change followed by a revert revive a rollout.
        versions = dict(assessment["versions"])
        for name in PIN_NAMES:
            key = f"target/{name}"
            versions[key] = observed["versions"][key]
        return {
            **_window(c),
            "contract": contract,
            "repository_id": str(repo),
            "proposal_sha256": proposal["proposal_sha256"],
            "review_sha256": proposal["review_sha256"],
            "guard_sha256": assessment["guard_sha256"],
            "versions": versions,
        }

    def bind(
        self,
        conn: Any,
        actor: WorkspaceContext,
        c: dict[str, Any],
        workflow: WorkflowRoute | None,
        setup_token: str | None,
        *,
        replay: bool,
    ) -> dict[str, Any]:
        prior = _binding(conn, c) if replay else None
        if workflow is None and prior is None:
            return c
        if workflow is None or (replay and prior is None):
            raise StateMismatchError("A canary cannot change its workflow binding")
        token = self.memory._token(setup_token, control=True)
        contract = workflow.contract()
        if prior is not None:
            _checked(prior, token, {**_window(c), "contract": contract})
            digest = prior["digest"]
        else:
            body = self._evidence(conn, actor, c, contract, token)
            payload, digest, mac = _signed(token, body)
            conn.execute(
                """INSERT INTO workflow_route_bindings
                (workspace_id,principal_id,canary_id,repository_id,item_id,revision_id,target,cache_sha256,body,digest,proof_mac)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)""",
                (
                    actor.workspace_id,
                    actor.principal_id,
                    c["id"],
                    body["repository_id"],
                    workflow.item_id,
                    workflow.revision_id,
                    workflow.target,
                    workflow.assessment_sha256,
                    payload,
                    digest,
                    mac,
                ),
            )
        return {**c, "binding_sha256": digest}

    def promote(
        self, conn: Any, actor: WorkspaceContext, c: dict[str, Any], expected: str, setup_token: str
    ) -> dict[str, Any]:
        token = self.memory._token(setup_token, control=True)
        operation_id(expected)
        _lock_routes(conn, c)
        b = _binding(conn, c)
        if b is None or b["digest"] != expected:
            raise StateMismatchError("Promotion requires the exact workflow binding")
        contract = _checked(b, token, _window(c))["contract"]
        digest = _promotion(conn, c, expected, token)
        if digest is None:
            _checked(b, token, self._evidence(conn, actor, c, contract, token))
            if not _current(conn, c):
                raise StateMismatchError("Workflow route is no longer current")
            sample = conn.execute(
                """SELECT v.id::text,v.outcome_sha256,v.evidence_sha256
                FROM model_route_canary_allocations a
                JOIN model_route_decisions d ON d.workspace_id=a.workspace_id AND d.policy_id=a.policy_id
                  AND d.allocation_key=a.decision_key
                JOIN model_route_outcome_reviews v ON v.workspace_id=d.workspace_id AND v.decision_id=d.id
                WHERE a.workspace_id=%s AND a.canary_id=%s AND a.policy_id=%s
                  AND v.verdict='acceptable' AND v.evaluator_revision=%s ORDER BY v.id""",
                (actor.workspace_id, c["id"], c["candidate_id"], contract["evaluator_revision"]),
            ).fetchall()
            if len(sample) != c["max_candidate_allocations"]:
                raise StateMismatchError(
                    "Promotion requires the full independently reviewed sample"
                )
            body = {
                **_scope(c),
                "kind": "workflow-promotion/v1",
                "binding_sha256": expected,
                "sample_sha256": content_hash(sample),
            }
            payload, digest, mac = _signed(token, body)
            conn.execute(
                """INSERT INTO workflow_route_promotions(workspace_id,principal_id,canary_id,body,digest,proof_mac)
                VALUES(%s,%s,%s,%s::jsonb,%s,%s)""",
                (actor.workspace_id, actor.principal_id, c["id"], payload, digest, mac),
            )
        # Return the original receipt even after rollback. It is never a new grant.
        return {"canary_id": c["id"], "binding_sha256": expected, "promotion_sha256": digest}

    def select(self, conn: Any, c: dict[str, Any], key: str, step_id: str | None) -> UUID:
        b = _binding(conn, c)
        if (b is None and step_id is not None) or (
            b is not None and step_id != b["body"]["contract"]["step_id"]
        ):
            raise StateMismatchError("Allocation must identify the bound workflow step")
        selected: UUID = conn.execute(
            """SELECT model_route_canary_choice(c,%s) AS policy_id FROM model_route_canaries c
            WHERE workspace_id=%s AND id=%s""",
            (key, c["workspace_id"], c["id"]),
        ).fetchone()["policy_id"]
        if b is not None and selected == c["candidate_id"]:
            token = self.memory._token()
            _checked(b, token, _window(c))
            _promotion(conn, c, b["digest"], token)
        return selected

    def inspect(self, conn: Any, c: dict[str, Any]) -> dict[str, Any]:
        _lock_routes(conn, c)
        b = _binding(conn, c)
        if b is None:
            raise StateMismatchError("Canary has no workflow binding")
        token = self.memory._token()
        contract = _checked(b, token, _window(c))["contract"]
        promotion = _promotion(conn, c, b["digest"], token)
        used = conn.execute(
            "SELECT count(*) AS n FROM model_route_canary_allocations WHERE workspace_id=%s AND canary_id=%s AND policy_id=%s",
            (c["workspace_id"], c["id"], c["candidate_id"]),
        ).fetchone()["n"]
        limit = c["max_candidate_allocations"] + (
            contract["max_promoted_allocations"] if promotion else 0
        )
        if c["rolled_back_at"] is not None:
            state = "rolled_back"
        elif not _current(conn, c):
            state = "stale"
        elif used >= limit:
            state = "exhausted"
        else:
            state = "promoted" if promotion else "canary"
        return {
            **_window(c),
            "contract": contract,
            "binding_sha256": b["digest"],
            "promotion_sha256": promotion,
            "state": state,
            "candidate_allocations": used,
            "allocation_limit": limit,
        }


def validate_workflow_dispatch(
    database: Database,
    actor: WorkspaceContext,
    conn: Any,
    job_id: UUID,
    artifacts: ArtifactStore | None,
) -> None:
    """Reopen signed source bytes before the durable dispatch mark. Never replay an effect."""
    # Recovery workers can run ordinary jobs before migration 70. Only a
    # candidate decision needs the workflow tables, which must then be readable.
    c = conn.execute(
        """SELECT c.* FROM model_route_decisions d JOIN model_route_canaries c
          ON c.workspace_id=d.workspace_id AND c.candidate_id=d.policy_id
        WHERE d.workspace_id=%s AND d.principal_id=%s AND d.job_id=%s""",
        (actor.workspace_id, actor.principal_id, job_id),
    ).fetchone()
    if c is None:
        return
    _lock_routes(conn, c)
    b = _binding(conn, c)
    if b is None:
        # A reviewed model canary can also be created without a workflow.
        return
    rollout = WorkflowRollout(database, artifacts)
    token = rollout.memory._token()
    contract = _checked(b, token, _window(c))["contract"]
    _promotion(conn, c, b["digest"], token)
    _checked(b, token, rollout._evidence(conn, actor, c, contract, token))
    if not _current(conn, c):
        raise StateMismatchError("Workflow route is no longer current")
