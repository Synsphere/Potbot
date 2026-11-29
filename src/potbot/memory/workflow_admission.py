"""Approve a verified atomic workflow as private memory for a sealed Syn subject."""

from __future__ import annotations

import hmac
import re
from collections.abc import Callable
from datetime import UTC
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

from potbot.context.service import native_skill_setup_token
from potbot.controller.atomic_graph_runtime import AtomicGraphService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.operation_workbench import operation_id
from potbot.domain.serialization import canonical_json, content_hash
from potbot.domain.syn import parse_ref
from potbot.memory.workflow_validity import WorkflowValidity, memory_instant
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import enqueue_job
from potbot.semantics.embers import EmberRevision

if TYPE_CHECKING:
    from potbot.persistence.artifacts import ArtifactStore
    from potbot.persistence.database import Database

POLICY = "potbot-verified-workflow-memory/v1"
NOTICE = "workflow_memory_head_changed"
_HISTORY_LIMIT = 100
_TIMED_VALUE_TYPE = "syn://type/potbot-timed-workflow-memory-ember"
_ITEM_KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_EMBER_TYPE = "syn://type/potbot-workflow-memory-ember"
_VALUE_TYPE = "synny://type/potbot-data-record"


def _identifier(value: object) -> UUID:
    if not isinstance(value, UUID):
        raise InvalidInputError("Memory requires an exact UUID")
    return value


def _text(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def _mac(token: str, body: dict[str, Any]) -> str:
    return hmac.digest(token.encode(), canonical_json(body).encode(), "sha256").hex()


def _proposal_body(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": POLICY + "/proposal",
        "workspace_id": str(row["workspace_id"]),
        "principal_id": str(row["principal_id"]),
        "item_id": str(row["item_id"]),
        "revision_id": str(row["id"]),
        "workflow_graph_id": str(row["workflow_graph_id"]),
        "snapshot_id": str(row["snapshot_id"]),
        "source_ref": row["source_type_ref"] or row["source_object_ref"],
        "expected_head": _text(row["expected_head"]),
        "review_sha256": row["review_sha256"],
        "ember": EmberRevision.from_dict(row["ember"]).to_dict(),
    }


def _decision_body(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": POLICY + "/decision",
        "workspace_id": str(row["workspace_id"]),
        "principal_id": str(row["principal_id"]),
        "item_id": str(row["item_id"]),
        "revision_id": str(row["revision_id"]),
        "observed_head": _text(row["observed_head"]),
        "decision": row["decision"],
        "generation": row["generation"],
        "event_id": _text(row["event_id"]),
        "outbox_id": _text(row["outbox_id"]),
        "proposal_sha256": row["proposal_sha256"],
    }


def _checked_proposal(row: dict[str, Any], token: str) -> dict[str, Any]:
    body = _proposal_body(row)
    digest = content_hash(body)
    if digest != row["proposal_sha256"] or not hmac.compare_digest(
        row["proof_mac"], _mac(token, body)
    ):
        raise StateMismatchError("Workflow memory proposal verification failed")
    return {**body, "proposal_sha256": digest}


def _recorded_decision_body(row: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    return {
        **body,
        "schema": "potbot-verified-workflow-memory/v2/decision",
        "recorded_at": row["created_at"].astimezone(UTC).isoformat(),
    }


def _checked_decision(row: dict[str, Any], token: str) -> dict[str, Any]:
    body = _decision_body(row)
    proof = row["proof_mac"]
    recorded = _recorded_decision_body(row, body)
    if hmac.compare_digest(proof, _mac(token, recorded)):
        return {**body, "recorded_at": recorded["recorded_at"]}
    if hmac.compare_digest(proof, _mac(token, body)):
        return body
    raise StateMismatchError("Workflow memory decision verification failed")


def _workflow_value(proposal: dict[str, Any]) -> tuple[dict[str, Any], WorkflowValidity]:
    ember = proposal["ember"]
    value = ember["value"]
    if ember["type_ref"] == _TIMED_VALUE_TYPE:
        validity = value["validity"]
        return value["review"], WorkflowValidity(validity["valid_from"], validity["valid_until"])
    # Older verified workflows carry no claim about when they apply.
    return value, WorkflowValidity()


def _subject(
    connection: Any, actor: WorkspaceContext, snapshot_id: UUID, owner_ref: str
) -> dict[str, Any]:
    subject = parse_ref(owner_ref)
    # Exact occurrence spelling stays in the foreign key. Type aliases resolve
    # to the same scoped graph key and are unique by slug in each snapshot.
    if subject.kind == "type":
        source_sql = "JOIN syn_types o ON o.workspace_id=s.workspace_id AND o.snapshot_id=s.id "
        match_sql = "split_part(o.ref,'/',4)=%s"
        target = subject.slug
    else:
        source_sql = "JOIN syn_objects o ON o.workspace_id=s.workspace_id AND o.snapshot_id=s.id "
        match_sql = "o.ref=%s"
        target = str(subject)
    row = connection.execute(
        "SELECT s.namespace_id,s.repository_id,o.ref FROM syn_snapshots s "
        "JOIN syn_snapshot_seals seal ON seal.workspace_id=s.workspace_id AND seal.snapshot_id=s.id "
        + source_sql
        + "WHERE s.workspace_id=%s AND s.id=%s AND "
        + match_sql,
        (actor.workspace_id, snapshot_id, target),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("Sealed memory subject is unavailable")
    return {
        "namespace_id": row["namespace_id"],
        "repository_id": row["repository_id"],
        "owner_ref": f"syn://{subject.kind}/{subject.slug}",
        "source_object_ref": row["ref"] if subject.kind != "type" else None,
        "source_type_ref": row["ref"] if subject.kind == "type" else None,
    }


def _lock_workflow(
    connection: Any, actor: WorkspaceContext, graph_id: UUID, repository_id: UUID
) -> None:
    graph = connection.execute(
        "SELECT state FROM atomic_graph_runs WHERE workspace_id=%s AND principal_id=%s "
        "AND id=%s FOR SHARE",
        (actor.workspace_id, actor.principal_id, graph_id),
    ).fetchone()
    if graph is None:
        raise ScopeDeniedError("Workflow is unavailable")
    if graph["state"] != "active":
        raise StateMismatchError("Workflow is no longer eligible for memory")
    rows = connection.execute(
        "SELECT n.job_id,j.state,e.repository_id FROM atomic_graph_nodes n "
        "JOIN jobs j ON j.workspace_id=n.workspace_id AND j.id=n.job_id "
        "JOIN episodes e ON e.workspace_id=j.workspace_id AND e.id=j.episode_id "
        "WHERE n.workspace_id=%s AND n.principal_id=%s AND n.graph_id=%s "
        "ORDER BY j.id FOR SHARE OF j",
        (actor.workspace_id, actor.principal_id, graph_id),
    ).fetchall()
    if not rows or any(row["repository_id"] != repository_id for row in rows):
        raise ScopeDeniedError("Workflow and memory subject must belong to one repository")
    if any(row["state"] != "succeeded" for row in rows):
        raise StateMismatchError("Workflow jobs have no successful settled result")


def _load_proposal(connection: Any, actor: WorkspaceContext, revision_id: UUID) -> dict[str, Any]:
    row = connection.execute(
        "SELECT r.* FROM memory_revisions r WHERE workspace_id=%s AND principal_id=%s AND id=%s",
        (actor.workspace_id, actor.principal_id, revision_id),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("Workflow memory proposal is unavailable")
    return dict(row)


def _head(connection: Any, actor: WorkspaceContext, item_id: UUID) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM memory_admissions WHERE workspace_id=%s AND principal_id=%s AND item_id=%s "
        "AND decision='accepted' ORDER BY generation DESC LIMIT 1",
        (actor.workspace_id, actor.principal_id, item_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _require_item(connection: Any, actor: WorkspaceContext, item_id: UUID) -> None:
    if not connection.execute(
        "SELECT 1 FROM memory_items WHERE workspace_id=%s AND principal_id=%s AND id=%s",
        (actor.workspace_id, actor.principal_id, _identifier(item_id)),
    ).fetchone():
        raise ScopeDeniedError("Workflow memory item is unavailable")


def _admitted_proposal(
    connection: Any,
    actor: WorkspaceContext,
    row: dict[str, Any],
    token: str,
) -> dict[str, Any]:
    proposal = _checked_proposal(_load_proposal(connection, actor, row["revision_id"]), token)
    if row["proposal_sha256"] != proposal["proposal_sha256"]:
        raise StateMismatchError("Workflow memory head differs from its proposal")
    return proposal


class WorkflowMemoryService:
    def __init__(
        self,
        database: Database,
        *,
        artifacts: ArtifactStore | None = None,
        setup_token: Callable[[], str | None] = native_skill_setup_token,
    ) -> None:
        self.database = database
        self.workflows = AtomicGraphService(database, artifacts=artifacts)
        self._setup_token = setup_token

    def _token(self, presented: str | None = None, *, control: bool = False) -> str:
        token = self._setup_token()
        if (
            not isinstance(token, str)
            or not 32 <= len(token) <= 4096
            or any(not 33 <= ord(char) <= 126 for char in token)
            or (
                control
                and (
                    not isinstance(presented, str)
                    or len(presented) != len(token)
                    or not presented.isascii()
                    or not hmac.compare_digest(token, presented)
                )
            )
        ):
            raise ScopeDeniedError("Current native operator authority is required")
        return token

    def propose(
        self,
        actor: WorkspaceContext,
        snapshot_id: UUID,
        owner_ref: str,
        item_key: str,
        workflow_graph_id: UUID,
        review_sha256: str,
        expected_head: UUID | None,
        *,
        setup_token: str,
        validity: WorkflowValidity | None = None,
    ) -> dict[str, Any]:
        token = self._token(setup_token, control=True)
        _identifier(snapshot_id)
        _identifier(workflow_graph_id)
        operation_id(review_sha256)
        if expected_head is not None:
            _identifier(expected_head)
        if not isinstance(item_key, str) or len(item_key) > 80 or not _ITEM_KEY.fullmatch(item_key):
            raise InvalidInputError("Memory key must be a bounded lowercase slug")
        with self.database.transaction(actor) as connection:
            subject = _subject(connection, actor, snapshot_id, owner_ref)
            _lock_workflow(connection, actor, workflow_graph_id, subject["repository_id"])
            review = self.workflows.review_reuse(actor, workflow_graph_id)
            if review["review_sha256"] != review_sha256:
                raise RevisionConflictError("Workflow differs from the reviewed evidence")
            graph_id = uuid5(
                actor.workspace_id,
                f"object-memory:{subject['namespace_id']}:{subject['owner_ref']}",
            )
            item_id = uuid5(graph_id, item_key)
            revision_inputs: list[object] = [
                str(snapshot_id),
                str(workflow_graph_id),
                review_sha256,
                _text(expected_head),
            ]
            if validity is not None:
                revision_inputs.append(validity.to_dict())
            revision_id = uuid5(item_id, content_hash(revision_inputs))
            connection.execute(
                "INSERT INTO object_memory_graphs(workspace_id,id,principal_id,namespace_id,owner_ref) "
                "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (
                    actor.workspace_id,
                    graph_id,
                    actor.principal_id,
                    subject["namespace_id"],
                    subject["owner_ref"],
                ),
            )
            connection.execute(
                "INSERT INTO memory_items(workspace_id,id,principal_id,graph_id,item_key) "
                "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                (actor.workspace_id, item_id, actor.principal_id, graph_id, item_key),
            )
            if not connection.execute(
                "SELECT 1 FROM memory_items WHERE workspace_id=%s AND principal_id=%s AND id=%s",
                (actor.workspace_id, actor.principal_id, item_id),
            ).fetchone():
                raise ScopeDeniedError("Object memory belongs to another owner")
            ember = EmberRevision.create(
                f"syn://ember/workflow-memory-{item_id.hex}",
                _EMBER_TYPE if validity is None else _TIMED_VALUE_TYPE,
                _VALUE_TYPE,
                review if validity is None else {"review": review, "validity": validity.to_dict()},
                visibility="private",
            )
            fields = {
                "workspace_id": actor.workspace_id,
                "id": revision_id,
                "principal_id": actor.principal_id,
                "item_id": item_id,
                "workflow_graph_id": workflow_graph_id,
                "snapshot_id": snapshot_id,
                "source_object_ref": subject["source_object_ref"],
                "source_type_ref": subject["source_type_ref"],
                "expected_head": expected_head,
                "review_sha256": review_sha256,
                "ember": ember.to_dict(),
            }
            body = _proposal_body(fields)
            digest = content_hash(body)
            connection.execute(
                "INSERT INTO memory_revisions(workspace_id,id,principal_id,item_id,workflow_graph_id,"
                "snapshot_id,source_object_ref,source_type_ref,expected_head,review_sha256,ember,"
                "proposal_sha256,proof_mac) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s) "
                "ON CONFLICT (workspace_id,id) DO NOTHING",
                (
                    *[
                        fields[key]
                        for key in (
                            "workspace_id",
                            "id",
                            "principal_id",
                            "item_id",
                            "workflow_graph_id",
                            "snapshot_id",
                            "source_object_ref",
                            "source_type_ref",
                            "expected_head",
                            "review_sha256",
                        )
                    ],
                    canonical_json(fields["ember"]),
                    digest,
                    _mac(token, body),
                ),
            )
            retained = _checked_proposal(_load_proposal(connection, actor, revision_id), token)
            if retained["proposal_sha256"] != digest:
                raise RevisionConflictError("Workflow memory proposal differs on replay")
            return retained

    def decide(
        self,
        actor: WorkspaceContext,
        revision_id: UUID,
        proposal_sha256: str,
        *,
        approve: bool,
        setup_token: str,
    ) -> dict[str, Any]:
        token = self._token(setup_token, control=True)
        _identifier(revision_id)
        operation_id(proposal_sha256)
        if type(approve) is not bool:
            raise InvalidInputError("An explicit workflow memory decision is required")
        with self.database.transaction(actor) as connection:
            row = _load_proposal(connection, actor, revision_id)
            proposal = _checked_proposal(row, token)
            if proposal["proposal_sha256"] != proposal_sha256:
                raise RevisionConflictError("Approval must identify the exact retained proposal")
            item_id = row["item_id"]
            # A transaction-scoped item lock makes the append-only accepted
            # generation a CAS. No writable pointer can roll the head back.
            connection.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (int.from_bytes(item_id.bytes[:8], "big", signed=True),),
            )
            prior = connection.execute(
                "SELECT * FROM memory_admissions WHERE workspace_id=%s AND principal_id=%s AND revision_id=%s",
                (actor.workspace_id, actor.principal_id, revision_id),
            ).fetchone()
            if prior is not None:
                decision = _checked_decision(dict(prior), token)
                if decision["proposal_sha256"] != proposal_sha256:
                    raise StateMismatchError("Workflow memory decision differs from its proposal")
                if (decision["decision"] != "rejected") != approve:
                    raise RevisionConflictError("Workflow memory decision already recorded")
                return decision

            head = _head(connection, actor, item_id)
            if head is not None:
                _checked_decision(head, token)
            observed = head["revision_id"] if head else None
            generation = event_id = outbox_id = None
            decision_name = "rejected"
            if approve:
                if observed != row["expected_head"]:
                    decision_name = "conflict"
                else:
                    subject = _subject(
                        connection, actor, row["snapshot_id"], proposal["source_ref"]
                    )
                    _lock_workflow(
                        connection, actor, row["workflow_graph_id"], subject["repository_id"]
                    )
                    review = self.workflows.review_reuse(actor, row["workflow_graph_id"])
                    retained_review, _ = _workflow_value(proposal)
                    if review["review_sha256"] != row["review_sha256"] or review != retained_review:
                        raise RevisionConflictError("Retained workflow verification changed")
                    decision_name = "accepted"
                    generation = head["generation"] + 1 if head else 1
                    event = append_event(
                        connection,
                        actor,
                        "workflow_memory_admitted",
                        producer_kind="human",
                        producer_id=str(actor.principal_id),
                        details={"revision_id": str(revision_id), "generation": generation},
                    )
                    event_id = event["id"]
                    outbox_id = enqueue_job(
                        connection,
                        actor,
                        job_key=f"workflow-memory:{revision_id}",
                        job_type=NOTICE,
                        event_id=event_id,
                        policy_version=POLICY,
                    )["id"]
            recorded_at = connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if head is not None:
                recorded_at = max(head["created_at"], recorded_at)
            fields = {
                "workspace_id": actor.workspace_id,
                "principal_id": actor.principal_id,
                "item_id": item_id,
                "revision_id": revision_id,
                "observed_head": observed,
                "decision": decision_name,
                "generation": generation,
                "event_id": event_id,
                "outbox_id": outbox_id,
                "proposal_sha256": proposal_sha256,
                "created_at": recorded_at,
            }
            decision = _decision_body(fields)
            connection.execute(
                "INSERT INTO memory_admissions(workspace_id,principal_id,item_id,revision_id,observed_head,"
                "decision,generation,event_id,outbox_id,proposal_sha256,created_at,proof_mac)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (*fields.values(), _mac(token, _recorded_decision_body(fields, decision))),
            )
            return {**decision, "recorded_at": recorded_at.astimezone(UTC).isoformat()}

    def inspect(self, actor: WorkspaceContext, revision_id: UUID) -> dict[str, Any]:
        token = self._token()
        with self.database.transaction(actor) as connection:
            row = _load_proposal(connection, actor, _identifier(revision_id))
            proposal = _checked_proposal(row, token)
            decision = connection.execute(
                "SELECT * FROM memory_admissions WHERE workspace_id=%s AND principal_id=%s AND revision_id=%s",
                (actor.workspace_id, actor.principal_id, revision_id),
            ).fetchone()
            body = _checked_decision(dict(decision), token) if decision is not None else None
            if body is not None and body["proposal_sha256"] != proposal["proposal_sha256"]:
                raise StateMismatchError("Workflow memory decision differs from its proposal")
            return {"proposal": proposal, "decision": body}

    def head(self, actor: WorkspaceContext, item_id: UUID) -> dict[str, Any]:
        token = self._token()
        with self.database.transaction(actor) as connection:
            _require_item(connection, actor, item_id)
            row = _head(connection, actor, item_id)
            if row is None:
                return {"item_id": str(item_id), "head": None}
            decision = _checked_decision(row, token)
            proposal = _admitted_proposal(connection, actor, row, token)
            return {"item_id": str(item_id), "head": {"proposal": proposal, "decision": decision}}

    def as_of(
        self,
        actor: WorkspaceContext,
        item_id: UUID,
        *,
        valid_at: str,
        known_at: str,
    ) -> dict[str, Any]:
        """Inspect accepted history at independent valid-time and recorded-time cuts."""
        token = self._token()
        valid, known = memory_instant(valid_at), memory_instant(known_at)
        query = {
            "item_id": str(item_id),
            "valid_at": valid.isoformat(),
            "known_at": known.isoformat(),
        }
        with self.database.transaction(actor) as connection:
            _require_item(connection, actor, item_id)
            rows = connection.execute(
                "SELECT * FROM memory_admissions WHERE workspace_id=%s AND principal_id=%s "
                "AND item_id=%s AND decision='accepted' ORDER BY generation DESC LIMIT %s",
                (actor.workspace_id, actor.principal_id, item_id, _HISTORY_LIMIT + 1),
            ).fetchall()
            for row in rows[:_HISTORY_LIMIT]:
                decision = _checked_decision(dict(row), token)
                if row["created_at"] > known:
                    continue
                proposal = _admitted_proposal(connection, actor, row, token)
                _, validity = _workflow_value(proposal)
                match = validity.contains(valid)
                if match == "outside":
                    continue
                if match == "unknown":
                    return {**query, "status": "validity_unknown", "head": None}
                return {
                    **query,
                    "status": "accepted",
                    "head": {
                        "proposal": proposal,
                        "decision": decision,
                        "recorded_at": row["created_at"].astimezone(UTC).isoformat(),
                    },
                }
            status = "history_limit" if len(rows) > _HISTORY_LIMIT else "no_applicable_revision"
            return {**query, "status": status, "head": None}
