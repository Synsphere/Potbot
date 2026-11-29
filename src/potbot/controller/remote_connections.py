"""Owner/setup-authorized Connect controls using existing protected Prepare records."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from potbot.controller.live_configuration import require_owner
from potbot.controller.remote_provisioning import latest_event as preparation_event
from potbot.controller.remote_provisioning import load_request as preparation_request
from potbot.controller.remote_provisioning import source_prepare
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.domain.live_controls import identity
from potbot.domain.remote_connections import OPERATION, SCHEMA, progress, proof, review
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database, idempotent_command


def prepared(
    connection: Any, context: WorkspaceContext, accepted: dict[str, Any]
) -> dict[str, Any]:
    source = preparation_request(connection, context, accepted["prepareRequestId"])
    event = preparation_event(connection, context, accepted["prepareRequestId"])
    selected = source["result"]["review"]
    original = selected
    if selected["action"] in {"reconcile", "resume"}:
        original = source_prepare(connection, context, selected)["result"]["review"]
    if (
        original["action"] != "prepare"
        or content_hash(selected) != accepted["prepareReviewSha256"]
        or not event
        or event["state"] != "prepared"
        or event["command_id"] != source["id"]
        or event["review_sha256"] != content_hash(selected)
        or event["receipt_sha256"] != accepted["prepareReceiptSha256"]
        or event["receipt"]["manifestSha256"] != original["manifestSha256"]
    ):
        raise RevisionConflictError(
            "Connect requires the exact completed native preparation receipt"
        )
    return {"review": original, "confirmationReview": selected, "receipt": event["receipt"]}


def load_request(connection: Any, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
    identity(request_id)
    row = connection.execute(
        "SELECT * FROM command_results WHERE workspace_id=%s AND operation=%s AND principal_id=%s "
        "AND idempotency_key=%s",
        (
            context.workspace_id,
            OPERATION,
            context.principal_id,
            str(context.principal_id) + ":" + request_id,
        ),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("The connection request is unavailable in this owner scope")
    selected = review(row["result"]["review"])
    if row["request_hash"] != content_hash(selected) or selected["requestId"] != request_id:
        raise RevisionConflictError("The retained connection review changed")
    return dict(row)


def latest_event(
    connection: Any, context: WorkspaceContext, request_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM remote_connection_events WHERE workspace_id=%s AND request_id=%s AND principal_id=%s "
        "ORDER BY sequence DESC LIMIT 1",
        (context.workspace_id, UUID(request_id), context.principal_id),
    ).fetchone()
    return dict(row) if row else None


def status(connection: Any, context: WorkspaceContext, row: dict[str, Any]) -> dict[str, Any]:
    accepted = review(row["result"]["review"])
    source = prepared(connection, context, accepted)
    event = latest_event(connection, context, accepted["requestId"])
    node, target = (
        source["review"]["input"]["node"]["id"],
        source["review"]["input"]["target_workspace_id"],
    )
    if event and (
        event["command_id"] != row["id"]
        or event["review_sha256"] != content_hash(accepted)
        or str(event["node_id"]) != node
        or str(event["target_workspace_id"]) != target
    ):
        raise RevisionConflictError("Native connection status belongs to another preparation")
    return progress(
        {
            "schema": SCHEMA,
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "requestId": accepted["requestId"],
            "review": accepted,
            "reviewSha256": content_hash(accepted),
            "nodeId": node,
            "targetWorkspaceId": target,
            "state": event["state"] if event else "requested",
            "reason": event["reason"] if event else "awaiting_native_operator",
            "receipt": event["receipt"] if event else None,
            "receiptSha256": event["receipt_sha256"] if event else None,
            "recordedAt": (event["created_at"] if event else row["recorded_at"]).isoformat(),
        },
        accepted,
        context,
    )


class RemoteConnections:
    def __init__(self, database: Database) -> None:
        self.database = database

    def request(self, context: WorkspaceContext, value: Any, setup_token: str) -> dict[str, Any]:
        accepted = review(value)
        with self.database.transaction(context) as connection:
            require_owner(connection, context)

            def create() -> dict[str, Any]:
                prepared(connection, context, accepted)
                return {
                    "schema": SCHEMA,
                    "workspaceId": str(context.workspace_id),
                    "principalId": str(context.principal_id),
                    "review": accepted,
                    "proof": proof(context, accepted, setup_token),
                }

            idempotent_command(
                connection,
                context,
                OPERATION,
                str(context.principal_id) + ":" + accepted["requestId"],
                accepted,
                create,
            )
            return status(
                connection, context, load_request(connection, context, accepted["requestId"])
            )

    def read(self, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            return status(connection, context, load_request(connection, context, request_id))

    def list(self, context: WorkspaceContext) -> dict[str, Any]:
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            rows = connection.execute(
                "SELECT * FROM command_results WHERE workspace_id=%s AND operation=%s AND principal_id=%s "
                "ORDER BY recorded_at DESC,id LIMIT 101",
                (context.workspace_id, OPERATION, context.principal_id),
            ).fetchall()
            return {
                "schema": SCHEMA,
                "workspaceId": str(context.workspace_id),
                "principalId": str(context.principal_id),
                "requests": [status(connection, context, dict(row)) for row in rows[:100]],
                "truncated": len(rows) > 100,
            }
