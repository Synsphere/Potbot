"""Owner/setup-authorized requests; only the native operator writes receipts."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from potbot.controller.live_configuration import require_owner
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_provisioning import (
    OPERATION,
    SCHEMA,
    inspection_for_prepare,
    proof,
    public_progress,
    review,
)
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database, idempotent_command


def load_request(connection: Any, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM command_results WHERE workspace_id=%s AND operation=%s "
        "AND idempotency_key=%s AND principal_id=%s",
        (
            context.workspace_id,
            OPERATION,
            str(context.principal_id) + ":" + request_id,
            context.principal_id,
        ),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("The remote request is unavailable in this owner scope")
    accepted = review(row["result"]["review"], context)
    if accepted["requestId"] != request_id or row["request_hash"] != content_hash(accepted):
        raise RevisionConflictError("The retained provisioning review is changed")
    return dict(row)


def latest_event(
    connection: Any, context: WorkspaceContext, request_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM remote_provisioning_events WHERE workspace_id=%s AND request_id=%s "
        "AND principal_id=%s ORDER BY sequence DESC LIMIT 1",
        (context.workspace_id, UUID(request_id), context.principal_id),
    ).fetchone()
    return dict(row) if row else None


def progress(connection: Any, context: WorkspaceContext, row: dict[str, Any]) -> dict[str, Any]:
    accepted = review(row["result"]["review"], context)
    event = latest_event(connection, context, accepted["requestId"])
    if event and (
        event["command_id"] != row["id"] or event["review_sha256"] != content_hash(accepted)
    ):
        raise RevisionConflictError("Native progress belongs to another reviewed command")
    return public_progress(
        {
            "schema": SCHEMA,
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "requestId": accepted["requestId"],
            "review": accepted,
            "reviewSha256": content_hash(accepted),
            "state": event["state"] if event else "requested",
            "reason": event["reason"] if event else "awaiting_native_operator",
            "receipt": event["receipt"] if event else None,
            "receiptSha256": event["receipt_sha256"] if event else None,
            "recordedAt": (event["created_at"] if event else row["recorded_at"]).isoformat(),
        },
        accepted,
        context,
    )


def source_prepare(
    connection: Any, context: WorkspaceContext, accepted: dict[str, Any]
) -> dict[str, Any]:
    original = load_request(connection, context, accepted["sourceRequestId"])
    source = review(original["result"]["review"], context)
    if source["action"] != "prepare" or content_hash(source) != accepted["sourceReviewSha256"]:
        raise ScopeDeniedError("Recovery must name the original immutable preparation review")
    return original


def checked_inspection(
    connection: Any, context: WorkspaceContext, accepted: dict[str, Any], now: datetime
) -> dict[str, Any]:
    original = load_request(connection, context, accepted["inspectionRequestId"])
    found = latest_event(connection, context, accepted["inspectionRequestId"])
    if (
        original["result"]["review"]["action"] != "inspect"
        or not found
        or found["state"] != "inspected"
        or found["receipt_sha256"] != accepted["inspectionSha256"]
    ):
        raise RevisionConflictError("A completed native authenticated inspection is required")
    inspection_for_prepare(accepted, found["receipt"], context, now)
    return dict(found["receipt"])


class RemoteProvisioning:
    def __init__(self, database: Database) -> None:
        self.database = database

    def request(self, context: WorkspaceContext, value: Any, setup_token: str) -> dict[str, Any]:
        accepted = review(value, context)
        with self.database.transaction(context) as connection:
            require_owner(connection, context)

            def create() -> dict[str, Any]:
                now = connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
                if accepted["action"] == "prepare":
                    checked_inspection(connection, context, accepted, now)
                elif accepted["action"] in {"reconcile", "resume"}:
                    original = source_prepare(connection, context, accepted)
                    previous = latest_event(
                        connection, context, original["result"]["review"]["requestId"]
                    )
                    if previous is None:
                        raise RevisionConflictError(
                            "The original request has not reached the native operator"
                        )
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
            return progress(
                connection, context, load_request(connection, context, accepted["requestId"])
            )

    def read(self, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
        from potbot.domain.live_controls import identity

        identity(request_id)
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            return progress(connection, context, load_request(connection, context, request_id))

    def list(self, context: WorkspaceContext) -> dict[str, Any]:
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            rows = connection.execute(
                "SELECT result FROM command_results WHERE workspace_id=%s AND principal_id=%s "
                "AND operation=%s ORDER BY recorded_at DESC,id LIMIT 101",
                (context.workspace_id, context.principal_id, OPERATION),
            ).fetchall()
            identities = [
                review(row["result"]["review"], context)["requestId"] for row in rows[:100]
            ]
        return {
            "schema": SCHEMA,
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "requestIds": identities,
            "truncated": len(rows) > 100,
        }
