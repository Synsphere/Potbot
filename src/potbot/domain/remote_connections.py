"""Public connection reviews and projections; native receipts remain protected."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.live_controls import digest, identity
from potbot.domain.serialization import canonical_json, content_hash

OPERATION = "remote_connections/v1"
SCHEMA = "potbot.remote-connections/1"
STATES = frozenset(
    {
        "requested",
        "accepted",
        "awaiting_unlock",
        "enrolling",
        "activating",
        "connecting",
        "connected",
        "degraded",
        "disconnected",
        "revoked",
        "blocked",
        "needs_reconciliation",
    }
)
PERMISSIONS = frozenset(
    {
        "workspace.inspect",
        "tool.execute",
        "model.invoke",
        "apps.launch",
        "apps.view",
        "apps.input",
        "apps.terminate",
    }
)


def review(value: Any) -> dict[str, Any]:
    try:
        if (
            type(value) is not dict
            or set(value)
            != {
                "requestId",
                "action",
                "prepareRequestId",
                "prepareReviewSha256",
                "prepareReceiptSha256",
                "confirm",
            }
            or value["confirm"] is not True
            or value["action"] not in {"connect", "reconnect", "disconnect"}
        ):
            raise ValueError
        identity(value["requestId"])
        identity(value["prepareRequestId"])
        digest(value["prepareReviewSha256"])
        digest(value["prepareReceiptSha256"])
        if value["requestId"] == value["prepareRequestId"]:
            raise ValueError
        return dict(value)
    except (ValueError, TypeError, KeyError):
        raise InvalidInputError("An exact confirmed connection review is required") from None


def proof(context: WorkspaceContext, value: Any, setup_token: str) -> str:
    if not isinstance(setup_token, str) or not 32 <= len(setup_token) <= 4096:
        raise ScopeDeniedError("Native connection setup capability is unavailable")
    return hmac.new(
        setup_token.encode(),
        canonical_json(
            [OPERATION, str(context.workspace_id), str(context.principal_id), review(value)]
        ).encode(),
        hashlib.sha256,
    ).hexdigest()


def receipt(
    value: Any,
    *,
    context: WorkspaceContext,
    node_id: str,
    target_id: str,
    prepare_receipt_sha256: str,
) -> dict[str, Any]:
    try:
        fields = {
            "schema",
            "nodeId",
            "workspaceId",
            "principalId",
            "targetWorkspaceId",
            "prepareReceiptSha256",
            "connectionId",
            "operatorSha256",
            "localNodeSha256",
            "remoteNodeSha256",
            "localBootId",
            "remoteBootId",
            "peerId",
            "transport",
            "challengeSha256",
            "environmentSha256",
            "observedAt",
            "expiresAt",
            "capabilities",
        }
        if (
            type(value) is not dict
            or set(value) != fields
            or value["schema"] != "potbot.remote-connection-receipt/1"
            or value["workspaceId"] != str(context.workspace_id)
            or value["principalId"] != str(context.principal_id)
            or value["nodeId"] != node_id
            or value["targetWorkspaceId"] != target_id
            or value["prepareReceiptSha256"] != prepare_receipt_sha256
            or value["transport"] != "tcp/noise/yamux/gossipsub"
        ):
            raise ValueError
        for name in ("nodeId", "targetWorkspaceId", "connectionId"):
            identity(value[name])
        for name in (
            "operatorSha256",
            "localNodeSha256",
            "remoteNodeSha256",
            "challengeSha256",
            "environmentSha256",
        ):
            digest(value[name])
        if (
            value["localNodeSha256"] in {value["remoteNodeSha256"], value["operatorSha256"]}
            or value["remoteNodeSha256"] == value["operatorSha256"]
        ):
            raise ValueError
        for name in ("localBootId", "remoteBootId"):
            if (
                not isinstance(value[name], str)
                or len(value[name]) != 32
                or any(char not in "0123456789abcdef" for char in value[name])
                or bytes.fromhex(value[name]) == bytes(16)
            ):
                raise ValueError
        if (
            not isinstance(value["peerId"], str)
            or not 32 <= len(value["peerId"]) <= 128
            or not value["peerId"].isalnum()
        ):
            raise ValueError
        at, expires = (datetime.fromisoformat(value[name]) for name in ("observedAt", "expiresAt"))
        if (
            at.utcoffset() is None
            or expires.utcoffset() is None
            or not 0 < (expires - at).total_seconds() <= 30
        ):
            raise ValueError
        capabilities = value["capabilities"]
        if (
            type(capabilities) is not dict
            or set(capabilities) != {"tools", "models", "gui"}
            or any(type(item) is not bool for item in capabilities.values())
        ):
            raise ValueError
        return dict(value)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise InvalidInputError(
            "Native connection receipt differs from the reviewed workspace"
        ) from None


def progress(
    value: Any, accepted: Any, context: WorkspaceContext, *, now: datetime | None = None
) -> dict[str, Any]:
    selected = review(accepted)
    try:
        fields = {
            "schema",
            "workspaceId",
            "principalId",
            "requestId",
            "review",
            "reviewSha256",
            "nodeId",
            "targetWorkspaceId",
            "state",
            "reason",
            "receipt",
            "receiptSha256",
            "recordedAt",
        }
        if (
            type(value) is not dict
            or set(value) != fields
            or value["schema"] != SCHEMA
            or value["workspaceId"] != str(context.workspace_id)
            or value["principalId"] != str(context.principal_id)
            or value["review"] != selected
            or value["requestId"] != selected["requestId"]
            or value["reviewSha256"] != content_hash(selected)
            or value["state"] not in STATES
        ):
            raise ValueError
        for name in ("nodeId", "targetWorkspaceId"):
            identity(value[name])
        reason = value["reason"]
        if (
            not isinstance(reason, str)
            or not 1 <= len(reason) <= 100
            or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in reason)
        ):
            raise ValueError
        if datetime.fromisoformat(value["recordedAt"]).utcoffset() is None:
            raise ValueError
        result = dict(value)
        if value["receipt"] is None:
            if value["receiptSha256"] is not None or value["state"] == "connected":
                raise ValueError
        else:
            checked = receipt(
                value["receipt"],
                context=context,
                node_id=value["nodeId"],
                target_id=value["targetWorkspaceId"],
                prepare_receipt_sha256=selected["prepareReceiptSha256"],
            )
            if value["receiptSha256"] != content_hash(checked):
                raise ValueError
            current = now or datetime.now(UTC)
            at, expires = (
                datetime.fromisoformat(checked[name]) for name in ("observedAt", "expiresAt")
            )
            if value["state"] == "connected" and not at <= current < expires:
                result.update(state="degraded", reason="fresh_connection_proof_required")
        return result
    except (ValueError, TypeError, KeyError, OverflowError):
        raise InvalidInputError(
            "Remote connection status is invalid or outside the owner scope"
        ) from None
