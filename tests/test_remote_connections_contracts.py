"""Protected connection projections never promote stale or foreign receipts."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.remote_connections import SCHEMA, progress, proof, review
from potbot.domain.serialization import content_hash


def example():
    context = WorkspaceContext(uuid4(), uuid4())
    selected = review(
        {
            "requestId": str(uuid4()),
            "action": "connect",
            "prepareRequestId": str(uuid4()),
            "prepareReviewSha256": "12" * 32,
            "prepareReceiptSha256": "34" * 32,
            "confirm": True,
        }
    )
    now = datetime.now(UTC)
    node, target = str(uuid4()), str(uuid4())
    receipt = {
        "schema": "potbot.remote-connection-receipt/1",
        "nodeId": node,
        "workspaceId": str(context.workspace_id),
        "principalId": str(context.principal_id),
        "targetWorkspaceId": target,
        "prepareReceiptSha256": selected["prepareReceiptSha256"],
        "connectionId": str(uuid4()),
        "operatorSha256": "56" * 32,
        "localNodeSha256": "78" * 32,
        "remoteNodeSha256": "90" * 32,
        "localBootId": "ab" * 16,
        "remoteBootId": "cd" * 16,
        "peerId": "12D3KooW" + "a" * 44,
        "transport": "tcp/noise/yamux/gossipsub",
        "challengeSha256": "de" * 32,
        "environmentSha256": "ef" * 32,
        "observedAt": now.isoformat(),
        "expiresAt": (now + timedelta(seconds=25)).isoformat(),
        "capabilities": {"tools": True, "models": False, "gui": False},
    }
    value = {
        "schema": SCHEMA,
        "workspaceId": str(context.workspace_id),
        "principalId": str(context.principal_id),
        "requestId": selected["requestId"],
        "review": selected,
        "reviewSha256": content_hash(selected),
        "nodeId": node,
        "targetWorkspaceId": target,
        "state": "connected",
        "reason": "native_route_qualified",
        "receipt": receipt,
        "receiptSha256": content_hash(receipt),
        "recordedAt": now.isoformat(),
    }
    return context, selected, value, now


def test_only_current_connection_proof_can_enable_use():
    context, selected, value, now = example()
    assert progress(value, selected, context, now=now)["state"] == "connected"
    stale = progress(value, selected, context, now=now + timedelta(seconds=26))
    assert stale["state"] == "degraded"
    assert stale["reason"] == "fresh_connection_proof_required"


def test_scope_prepare_receipt_and_setup_proof_are_exact():
    context, selected, value, now = example()
    with pytest.raises(InvalidInputError):
        progress(value, selected, WorkspaceContext(uuid4(), context.principal_id), now=now)
    with pytest.raises(InvalidInputError):
        review({**selected, "setup_token": "must-not-enter-a-review"})
    token = "fixture-only-setup-capability" * 2
    assert proof(context, selected, token) != proof(
        context, {**selected, "action": "disconnect"}, token
    )


def test_bootstrap_or_partial_service_state_cannot_claim_a_connected_route():
    context, selected, value, now = example()
    with pytest.raises(InvalidInputError):
        progress({**value, "receipt": None, "receiptSha256": None}, selected, context, now=now)
    changed = {**value["receipt"], "transport": "ssh"}
    with pytest.raises(InvalidInputError):
        progress(
            {**value, "receipt": changed, "receiptSha256": content_hash(changed)},
            selected,
            context,
            now=now,
        )
