"""Assess approved workflow memory against private, versioned target observations."""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import UTC
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.context.service import native_skill_setup_token
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.operation_workbench import operation_id
from potbot.domain.serialization import canonical_json, content_hash
from potbot.memory.workflow_admission import (
    WorkflowMemoryService,
    _admitted_proposal,
    _checked_decision,
    _head,
    _identifier,
    _mac,
)
from potbot.memory.workflow_guards import (
    EVALUATOR,
    dependencies,
    evaluate,
    observations,
    parse_guard,
    parse_manifest,
    target_key,
)
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import enqueue_job

if TYPE_CHECKING:
    from potbot.persistence.database import Database

REVALIDATE = "workflow_memory_revalidate"
REVALIDATION_POLICY = "potbot-workflow-applicability/v1"
_MAX_FANOUT = 128


def _scope(actor: WorkspaceContext, repo: UUID) -> dict[str, str]:
    return {
        "workspace_id": str(actor.workspace_id),
        "principal_id": str(actor.principal_id),
        "repository_id": str(repo),
    }


def _lock(conn: Any, actor: WorkspaceContext, repo: UUID) -> None:
    # Binding, publication and assessment agree on one serial order per owner and repository.
    digest = bytes.fromhex(content_hash(["workflow-applicability", _scope(actor, repo)]))
    conn.execute(
        "SELECT pg_advisory_xact_lock(%s)", (int.from_bytes(digest[:8], "big", signed=True),)
    )


def _lock_item(conn: Any, item: UUID) -> None:
    # Same lock as the accepted-head compare-and-swap. Always acquired after the repository lock.
    conn.execute(
        "SELECT pg_advisory_xact_lock(%s)", (int.from_bytes(item.bytes[:8], "big", signed=True),)
    )


def _item_repo(conn: Any, actor: WorkspaceContext, item: UUID) -> UUID:
    row = conn.execute(
        "SELECT n.repository_id FROM memory_items i "
        "JOIN object_memory_graphs g ON g.workspace_id=i.workspace_id AND g.id=i.graph_id "
        "JOIN syn_namespaces n ON n.workspace_id=g.workspace_id AND n.id=g.namespace_id "
        "WHERE i.workspace_id=%s AND i.principal_id=%s AND i.id=%s",
        (actor.workspace_id, actor.principal_id, _identifier(item)),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("Workflow memory item is unavailable")
    return UUID(str(row["repository_id"]))


def _checked(row: dict[str, Any], token: str, scope: dict[str, Any]) -> dict[str, Any]:
    body = row["body"]
    if (
        row["digest"] != content_hash(body)
        or not hmac.compare_digest(row["proof_mac"], _mac(token, body))
        or any(body.get(key) != value for key, value in scope.items())
    ):
        raise StateMismatchError("Workflow applicability receipt verification failed")
    return dict(body)


def _signed(token: str, body: dict[str, Any]) -> tuple[str, str, str]:
    return canonical_json(body), content_hash(body), _mac(token, body)


def _accepted(
    conn: Any,
    actor: WorkspaceContext,
    item: UUID,
    token: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = _head(conn, actor, item)
    if row is None:
        raise StateMismatchError("Workflow applicability requires an accepted revision")
    _checked_decision(row, token)
    return row, _admitted_proposal(conn, actor, row, token)


def _target(
    conn: Any,
    actor: WorkspaceContext,
    repo: UUID,
    target: str,
    token: str,
    *,
    generation: int | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workflow_memory_targets WHERE workspace_id=%s AND principal_id=%s "
        "AND repository_id=%s AND target=%s AND (%s::bigint IS NULL OR generation=%s) "
        "ORDER BY generation DESC LIMIT 1",
        (actor.workspace_id, actor.principal_id, repo, target, generation, generation),
    ).fetchone()
    if row is None:
        return None
    expected = {
        **_scope(actor, repo),
        "kind": "target",
        "target": target,
        "generation": row["generation"],
    }
    return {**_checked(row, token, expected), "observation_sha256": row["digest"]}


def _guard(
    row: dict[str, Any],
    actor: WorkspaceContext,
    repo: UUID,
    item: UUID,
    revision: UUID,
    token: str,
) -> dict[str, Any]:
    expected = {
        **_scope(actor, repo),
        "kind": "guard",
        "item_id": str(item),
        "revision_id": str(revision),
    }
    body = _checked(row, token, expected)
    if row["dependency_keys"] != [clause["key"] for clause in dependencies(body["definition"])]:
        raise StateMismatchError("Workflow applicability dependency index differs from its receipt")
    return body


def _linked_need(
    conn: Any,
    actor: WorkspaceContext,
    need: UUID | None,
    target: str | None,
    proposal: dict[str, Any],
) -> dict[str, Any] | None:
    if need is None:
        return None
    row = conn.execute(
        "SELECT s.current_revision_id,s.update_token FROM information_needs n "
        "JOIN need_status s ON s.workspace_id=n.workspace_id AND s.need_id=n.id "
        "WHERE n.workspace_id=%s AND n.id=%s AND s.status='resolved' AND EXISTS ("
        "  SELECT 1 FROM atomic_graph_nodes g JOIN jobs j ON j.workspace_id=g.workspace_id AND j.id=g.job_id "
        "  WHERE g.workspace_id=n.workspace_id AND g.principal_id=%s AND g.graph_id=%s AND j.episode_id=n.episode_id"
        ")",
        (actor.workspace_id, _identifier(need), actor.principal_id, proposal["workflow_graph_id"]),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError(
            "A linked need must have an exact resolution in an owned workflow episode"
        )
    return {
        "id": str(need),
        "target": target,
        "resolution_id": str(row["current_revision_id"]),
        "token": row["update_token"],
    }


def _reopen_need(conn: Any, actor: WorkspaceContext, need: dict[str, Any] | None) -> bool:
    if need is None:
        return False
    return (
        conn.execute(
            "UPDATE need_status SET status='open',update_token=update_token+1,updated_at=clock_timestamp() "
            "WHERE workspace_id=%s AND need_id=%s AND current_revision_id=%s AND update_token=%s "
            "AND status='resolved' RETURNING need_id",
            (actor.workspace_id, need["id"], need["resolution_id"], need["token"]),
        ).fetchone()
        is not None
    )


class WorkflowApplicabilityService:
    def __init__(
        self,
        database: Database,
        *,
        setup_token: Callable[[], str | None] = native_skill_setup_token,
    ) -> None:
        self.database = database
        self.memory = WorkflowMemoryService(database, setup_token=setup_token)

    def bind(
        self,
        actor: WorkspaceContext,
        item: UUID,
        revision: UUID,
        definition: object,
        *,
        setup_token: str,
        need: UUID | None = None,
        need_target: str | None = None,
    ) -> dict[str, Any]:
        """Bind an explicit guard to the exact authenticated accepted revision."""
        token = self.memory._token(setup_token, control=True)
        _identifier(revision)
        if (need is None) != (need_target is None):
            raise InvalidInputError("A linked need requires the exact target it relies on")
        if need is not None:
            _identifier(need)
            need_target = target_key(need_target)
        guard = parse_guard(definition)
        keys = [clause["key"] for clause in dependencies(guard)]
        with self.database.transaction(actor) as conn:
            repo = _item_repo(conn, actor, item)
            _lock(conn, actor, repo)
            _lock_item(conn, item)
            head, proposal = _accepted(conn, actor, item, token)
            if head["revision_id"] != revision:
                raise RevisionConflictError("Guard must identify the current accepted revision")
            previous = conn.execute(
                "SELECT * FROM workflow_memory_guards WHERE workspace_id=%s AND principal_id=%s AND revision_id=%s",
                (actor.workspace_id, actor.principal_id, revision),
            ).fetchone()
            if previous is not None:
                retained = _guard(previous, actor, repo, item, revision, token)
                linked = retained["need"] or {}
                if (
                    retained["definition"] != guard
                    or linked.get("id") != (str(need) if need else None)
                    or linked.get("target") != need_target
                ):
                    raise RevisionConflictError("Workflow applicability guard is already bound")
                return {**retained, "guard_sha256": previous["digest"]}
            body = {
                **_scope(actor, repo),
                "kind": "guard",
                "item_id": str(item),
                "revision_id": str(revision),
                "definition": guard,
                "need": _linked_need(conn, actor, need, need_target, proposal),
            }
            signed = _signed(token, body)
            conn.execute(
                "INSERT INTO workflow_memory_guards(workspace_id,principal_id,repository_id,item_id,"
                "revision_id,dependency_keys,body,digest,proof_mac) VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)",
                (actor.workspace_id, actor.principal_id, repo, item, revision, keys, *signed),
            )
            return {**body, "guard_sha256": signed[1]}

    def observe(
        self,
        actor: WorkspaceContext,
        repo: UUID,
        target: str,
        manifest: object,
        *,
        expected: str | None,
        setup_token: str,
    ) -> dict[str, Any]:
        """Publish measured target facts and fence only guards for changed inputs."""
        token = self.memory._token(setup_token, control=True)
        _identifier(repo)
        target = target_key(target)
        facts = parse_manifest(manifest)
        if expected is not None:
            operation_id(expected)
        with self.database.transaction(actor) as conn:
            if (
                conn.execute(
                    "SELECT 1 FROM repositories WHERE workspace_id=%s AND id=%s",
                    (actor.workspace_id, repo),
                ).fetchone()
                is None
            ):
                raise ScopeDeniedError("Applicability target repository is unavailable")
            _lock(conn, actor, repo)
            prior = _target(conn, actor, repo, target, token)
            if (
                prior is not None
                and prior["manifest"] == facts
                and expected
                in {
                    prior["observation_sha256"],
                    prior["predecessor"],
                }
            ):
                return prior
            if expected != (prior["observation_sha256"] if prior is not None else None):
                raise RevisionConflictError("Applicability target observation changed")

            before = observations(prior["manifest"]) if prior is not None else {}
            after = observations(facts)
            generation = prior["generation"] + 1 if prior is not None else 1
            changed = sorted(
                key for key in before.keys() | after.keys() if before.get(key) != after.get(key)
            )
            versions = dict(prior["versions"]) if prior is not None else {}
            versions.update(dict.fromkeys(changed, generation))
            if len(versions) > 256:
                raise InvalidInputError(
                    "Applicability target exceeds its retained dependency limit"
                )
            requests = (
                self._invalidate(conn, actor, repo, target, generation, changed, token)
                if prior is not None and changed
                else []
            )
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            body = {
                **_scope(actor, repo),
                "kind": "target",
                "target": target,
                "generation": generation,
                "recorded_at": now.astimezone(UTC).isoformat(),
                "predecessor": expected,
                "manifest": facts,
                "versions": versions,
                "revalidation": requests,
            }
            signed = _signed(token, body)
            conn.execute(
                "INSERT INTO workflow_memory_targets(workspace_id,principal_id,repository_id,target,generation,"
                "body,digest,proof_mac) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s)",
                (actor.workspace_id, actor.principal_id, repo, target, generation, *signed),
            )
            return {**body, "observation_sha256": signed[1]}

    @staticmethod
    def _invalidate(
        conn: Any,
        actor: WorkspaceContext,
        repo: UUID,
        target: str,
        generation: int,
        changed: list[str],
        token: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT g.* FROM workflow_memory_guards g JOIN memory_admissions a "
            "ON a.workspace_id=g.workspace_id AND a.principal_id=g.principal_id AND a.revision_id=g.revision_id "
            "WHERE g.workspace_id=%s AND g.principal_id=%s AND g.repository_id=%s "
            "AND g.dependency_keys && %s::text[] AND a.decision='accepted' AND NOT EXISTS ("
            " SELECT 1 FROM memory_admissions newer WHERE newer.workspace_id=a.workspace_id "
            " AND newer.principal_id=a.principal_id AND newer.item_id=a.item_id "
            " AND newer.decision='accepted' AND newer.generation>a.generation"
            ") AND EXISTS (SELECT 1 FROM workflow_memory_assessments seen WHERE "
            "seen.workspace_id=g.workspace_id AND seen.principal_id=g.principal_id "
            "AND seen.revision_id=g.revision_id AND seen.target=%s)"
            " ORDER BY g.item_id LIMIT %s",
            (actor.workspace_id, actor.principal_id, repo, changed, target, _MAX_FANOUT + 1),
        ).fetchall()
        if len(rows) > _MAX_FANOUT:
            raise StateMismatchError("Workflow applicability change exceeds bounded revalidation")
        requests = []
        for row in rows:
            item, revision = row["item_id"], row["revision_id"]
            _lock_item(conn, item)
            head, _ = _accepted(conn, actor, item, token)
            if head["revision_id"] != revision:
                continue
            guard = _guard(row, actor, repo, item, revision, token)
            matched = sorted(set(changed).intersection(row["dependency_keys"]))
            need = guard["need"]
            reopened = bool(need and need["target"] == target and _reopen_need(conn, actor, need))
            details = {
                "item_id": str(item),
                "revision_id": str(revision),
                "repository_id": str(repo),
                "target": target,
                "generation": generation,
                "changed_keys": matched,
                "resolved_need_reopened": reopened,
            }
            event = append_event(
                conn,
                actor,
                "workflow_memory_revalidation_requested",
                producer_kind="human",
                producer_id=str(actor.principal_id),
                details=details,
            )
            job = enqueue_job(
                conn,
                actor,
                job_key="workflow-revalidate-"
                + content_hash(
                    [str(actor.principal_id), str(repo), target, generation, str(revision)]
                ),
                job_type=REVALIDATE,
                event_id=event["id"],
                policy_version=REVALIDATION_POLICY,
            )
            requests.append({**details, "outbox_id": str(job["id"])})
        return requests

    def target(self, actor: WorkspaceContext, repo: UUID, target: str) -> dict[str, Any]:
        """Read the signed target head for readback and observation CAS."""
        token = self.memory._token()
        with self.database.transaction(actor) as conn:
            report = _target(conn, actor, _identifier(repo), target_key(target), token)
            if report is None:
                raise ScopeDeniedError("Applicability target observation is unavailable")
            return report

    def applicability(
        self,
        actor: WorkspaceContext,
        item: UUID,
        target: str,
        *,
        assess: bool = False,
    ) -> dict[str, Any]:
        """Read an exact cached assessment, or explicitly evaluate the scoped current input."""
        token = self.memory._token()
        target = target_key(target)
        with self.database.transaction(actor) as conn:
            repo = _item_repo(conn, actor, item)
            _lock(conn, actor, repo)
            _lock_item(conn, item)
            head = _head(conn, actor, item)
            return self._assess_locked(conn, actor, repo, item, target, token, head, assess=assess)

    @staticmethod
    def _assess_locked(
        conn: Any,
        actor: WorkspaceContext,
        repo: UUID,
        item: UUID,
        target: str,
        token: str,
        head: dict[str, Any] | None,
        *,
        assess: bool,
        observed: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        identity = {**_scope(actor, repo), "item_id": str(item), "target": target}
        if head is None:
            return _unknown(identity, "no_accepted_revision")
        decision = _checked_decision(head, token)
        _admitted_proposal(conn, actor, head, token)
        revision = head["revision_id"]
        identity["revision_id"] = str(revision)
        identity["proposal_sha256"] = decision["proposal_sha256"]
        row = conn.execute(
            "SELECT * FROM workflow_memory_guards WHERE workspace_id=%s AND principal_id=%s AND revision_id=%s",
            (actor.workspace_id, actor.principal_id, revision),
        ).fetchone()
        if row is None:
            return _unknown(identity, "no_guard")
        guard = _guard(row, actor, repo, item, revision, token)
        if observed is None:
            observed = _target(conn, actor, repo, target, token)
        if observed is None:
            return _unknown(identity, "no_target_observation")
        clauses = dependencies(guard["definition"])
        available = observations(observed["manifest"])
        values = {key: available.get(key) for key in row["dependency_keys"]}
        inputs = {
            **identity,
            "kind": "assessment",
            "evaluator": EVALUATOR,
            "guard_sha256": row["digest"],
            "pins": observed["manifest"]["pins"],
            "values": values,
            "versions": {key: observed["versions"].get(key, 0) for key in values},
        }
        cache_id = content_hash(inputs)
        previous = conn.execute(
            "SELECT * FROM workflow_memory_assessments WHERE workspace_id=%s "
            "AND principal_id=%s AND cache_sha256=%s",
            (actor.workspace_id, actor.principal_id, cache_id),
        ).fetchone()
        if previous is not None:
            if previous["target"] != target or previous["revision_id"] != revision:
                raise StateMismatchError(
                    "Workflow applicability cache scope differs from its receipt"
                )
            body = _checked(previous, token, {**inputs, "cache_sha256": cache_id})
            return {**body, "cache_hit": True}
        if not assess:
            return _unknown({**identity, "cache_sha256": cache_id}, "assessment_required")
        status, reasons = evaluate(clauses, values)
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        body = {
            **inputs,
            "status": status,
            "reasons": reasons,
            "cache_sha256": cache_id,
            "recorded_at": now.astimezone(UTC).isoformat(),
        }
        conn.execute(
            "INSERT INTO workflow_memory_assessments(workspace_id,principal_id,revision_id,"
            "target,cache_sha256,body,digest,proof_mac) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s)",
            (
                actor.workspace_id,
                actor.principal_id,
                revision,
                target,
                cache_id,
                *_signed(token, body),
            ),
        )
        return {**body, "cache_hit": False}


def _unknown(identity: dict[str, str], reason: str) -> dict[str, Any]:
    return {
        **identity,
        "evaluator": EVALUATOR,
        "status": "unknown_requires_check",
        "reasons": [{"reason": reason}],
        "cache_hit": False,
    }
