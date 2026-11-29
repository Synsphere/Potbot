"""Process scoped workflow revalidation requests through the existing outbox lease."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.context.service import native_skill_setup_token
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.memory.workflow_admission import _checked_decision, _head
from potbot.memory.workflow_applicability import (
    REVALIDATE,
    REVALIDATION_POLICY,
    WorkflowApplicabilityService,
    _item_repo,
    _lock,
    _lock_item,
    _target,
)
from potbot.memory.workflow_guards import target_key
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import JobLease, Outbox

if TYPE_CHECKING:
    from potbot.persistence.database import Database

_REQUEST = "workflow_memory_revalidation_requested"
_COMPLETION = "workflow_memory_revalidation_completed"


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise InvalidInputError("Workflow revalidation requires an exact UUID")
    try:
        identifier = UUID(value)
    except ValueError:
        raise InvalidInputError("Workflow revalidation requires an exact UUID") from None
    if str(identifier) != value:
        raise InvalidInputError("Workflow revalidation requires a canonical UUID")
    return identifier


class WorkflowRevalidationWorker:
    def __init__(
        self,
        db: Database,
        worker_id: str,
        *,
        setup_token: Callable[[], str | None] | None = None,
    ) -> None:
        self.db = db
        self.worker_id = worker_id
        self.outbox = Outbox(db)
        self.service = WorkflowApplicabilityService(
            db, setup_token=setup_token or native_skill_setup_token
        )

    def require_schema(self, actor: WorkspaceContext) -> None:
        """Check for private completion support before claiming queued requests."""
        with self.db.transaction(actor) as conn:
            ready = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute "
                "WHERE attrelid=pg_catalog.to_regclass('outbox_jobs') "
                "AND attname='completion_event_id' AND attnum>0 AND NOT attisdropped) AS ready"
            ).fetchone()["ready"]
        if not ready:
            raise CapabilityUnavailableError(
                "Workflow revalidation requires the private completion migration."
            )

    def run_once(
        self, actor: WorkspaceContext, *, lease_seconds: float = 30
    ) -> dict[str, Any] | None:
        # Check native custody before taking a lease or consuming an attempt.
        token = self.service.memory._token()
        lease = self.outbox.claim(
            actor, self.worker_id, lease_seconds=lease_seconds, job_type=REVALIDATE
        )
        if lease is None:
            return None
        try:
            return self._process(actor, lease, token)
        except (InvalidInputError, ScopeDeniedError, StateMismatchError):
            # Malformed or uncorroborated requests cannot become assessments.
            # If a replacement already owns the lease, leave its state alone.
            try:
                failed = self.outbox.fail(
                    actor, lease, error_code="invalid_revalidation_request", retryable=False
                )
            except RevisionConflictError:
                return _lease_lost(lease)
            return {
                "job_id": str(lease.job_id),
                "status": failed["status"],
                "outcome": "invalid_request",
            }
        except RevisionConflictError:
            return _lease_lost(lease)

    def _process(self, actor: WorkspaceContext, lease: JobLease, token: str) -> dict[str, Any]:
        if (
            lease.job_type != REVALIDATE
            or lease.policy_version != REVALIDATION_POLICY
            or lease.payload_id is not None
            or lease.worker_id != self.worker_id
            or lease.workspace_id != actor.workspace_id
        ):
            raise StateMismatchError("Unsupported workflow revalidation lease")
        with self.db.transaction(actor) as conn:
            event = conn.execute(
                "SELECT details FROM evidence_events WHERE workspace_id=%s AND id=%s "
                "AND event_type=%s AND producer_kind='human' AND producer_id=%s",
                (actor.workspace_id, lease.event_id, _REQUEST, str(actor.principal_id)),
            ).fetchone()
            if event is None:
                raise StateMismatchError("Workflow revalidation request event is unavailable")
            details = event["details"]
            repo = _uuid(details.get("repository_id"))
            item = _uuid(details.get("item_id"))
            revision = _uuid(details.get("revision_id"))
            target = target_key(details.get("target"))
            requested_generation = details.get("generation")
            if type(requested_generation) is not int or not 1 <= requested_generation < 2**63:
                raise InvalidInputError("Workflow revalidation requires an exact target generation")

            _lock(conn, actor, repo)
            _lock_item(conn, item)
            job = self.outbox._locked(conn, actor, lease)
            if (
                job["job_type"] != lease.job_type
                or job["event_id"] != lease.event_id
                or job["policy_version"] != lease.policy_version
                or job["payload_id"] is not None
                or _item_repo(conn, actor, item) != repo
            ):
                raise StateMismatchError("Workflow revalidation lease differs from its scope")
            requested = _target(conn, actor, repo, target, token, generation=requested_generation)
            if (
                requested is None
                or {**details, "outbox_id": str(lease.job_id)} not in requested["revalidation"]
            ):
                raise StateMismatchError(
                    "Workflow revalidation request has no signed target receipt"
                )

            head = _head(conn, actor, item)
            if head is None:
                raise StateMismatchError("Workflow revalidation no longer has an accepted history")
            result: dict[str, Any] = {
                "job_id": str(lease.job_id),
                "item_id": str(item),
                "revision_id": str(revision),
                "target": target,
                "requested_generation": requested_generation,
                "lease_generation": lease.generation,
            }
            if head["revision_id"] == revision:
                current = _target(conn, actor, repo, target, token)
                if current is None or current["generation"] < requested_generation:
                    raise StateMismatchError("Current workflow target observation is unavailable")
                assessment = self.service._assess_locked(
                    conn, actor, repo, item, target, token, head, assess=True, observed=current
                )
                result.update(
                    outcome=assessment["status"],
                    assessed_generation=current["generation"],
                    cache_sha256=assessment.get("cache_sha256"),
                )
            else:
                _checked_decision(head, token)
                result["outcome"] = "superseded_revision"
            completion = append_event(
                conn,
                actor,
                _COMPLETION,
                producer_kind="controller",
                producer_id=str(actor.principal_id),
                causation_id=lease.event_id,
                details=result,
            )
            settled = self.outbox._complete(conn, actor, lease, None, event_id=completion["id"])
            return {
                **result,
                "status": settled["status"],
                "completion_event_id": str(completion["id"]),
            }


def _lease_lost(lease: JobLease) -> dict[str, str]:
    return {"job_id": str(lease.job_id), "status": "lease_lost"}
