"""Separate native owner proof, one-use relay, and raw packet forwarding."""

import socket
import threading

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import (
    sign_native_owner_approval,
    sign_native_owner_viewer,
    verify_native_owner_viewer,
)
from potbot.tools.native_owner_viewer import NativeOwnerViewerAuthority
from potbot.tools.native_owner_viewer_routes import register_native_owner_viewer_routes
from tests.unit.test_native_owner_lifecycle import decide, fixture

KEY = "x" * 48
ORIGIN = "http://127.0.0.1:3100"


def test_viewer_proof_has_distinct_domain_and_nonce():
    life, inbox, owner, events, factory = fixture()
    row = life.request()
    approved = decide(inbox, owner, row)
    nonce = "b" * 32
    rev, digest, ident = approved["revision"], approved["scopeSha256"], approved["id"]
    proof = sign_native_owner_viewer(KEY, owner, ident, rev, digest, nonce, 100)
    verify_native_owner_viewer(KEY, owner, ident, rev, digest, nonce, 100, proof, now=100)
    approval_mac = sign_native_owner_approval(
        KEY, owner, ident, rev, digest, "approve-opaque-host-scope", 100
    )
    for wrong_nonce, wrong_mac, now in (
        (nonce, approval_mac, 100),
        ("c" * 32, proof, 100),
        (nonce, proof, 131),
    ):
        with pytest.raises(ScopeDeniedError):
            verify_native_owner_viewer(
                KEY, owner, ident, rev, digest, wrong_nonce, 100, wrong_mac, now=now
            )
    life.cancel()


def test_owner_ticket_and_raw_binary_relay(monkeypatch):
    life, inbox, owner, events, factory = fixture()
    authority = NativeOwnerViewerAuthority(inbox, healthy=lambda: True)
    pending = authority.register(life)
    active = decide(inbox, owner, pending)
    a, b = socket.socketpair()
    monkeypatch.setattr(factory.runtime, "claim_viewer", lambda scope: a)
    app = FastAPI()

    def authenticate(value):
        if value != "Bearer service":
            raise HTTPException(401)

    register_native_owner_viewer_routes(
        app,
        authority=authority,
        authenticate=authenticate,
        allowed_origins=frozenset({ORIGIN, "https://remote.invalid"}),
        approval_key=KEY,
        operator_healthy=lambda: True,
    )
    client = TestClient(app)
    from time import time

    issued = int(time())
    nonce = "a" * 32
    proof = sign_native_owner_viewer(
        KEY, owner, active["id"], active["revision"], active["scopeSha256"], nonce, issued
    )
    headers = {
        "Authorization": "Bearer service",
        "Origin": ORIGIN,
        "X-Potbot-Viewer-Time": str(issued),
        "X-Potbot-Viewer-Nonce": nonce,
        "X-Potbot-Viewer-Proof": proof,
    }
    body = {
        "decision": "open-native-owner",
        "revision": active["revision"],
        "scopeSha256": active["scopeSha256"],
        "confirm": True,
    }
    path = "/v1/xpra/native-owner-viewers/" + active["id"]
    assert (
        client.post(
            path, json=body, headers={**headers, "Origin": "https://remote.invalid"}
        ).status_code
        == 403
    )
    token = client.post(path, json=body, headers=headers)
    assert token.status_code == 200
    receipt = token.json()
    assert receipt["ownerControl"] is True and receipt["approvalId"] == active["id"]
    assert client.post(path, json=body, headers=headers).status_code == 409

    def echo():
        try:
            data = b.recv(8)
            b.sendall(data[::-1])
        finally:
            b.close()

    thread = threading.Thread(target=echo, daemon=True)
    thread.start()
    url = "/v1/xpra/native-owner/ws?ticket=" + receipt["ticket"]
    with client.websocket_connect(url, headers={"Origin": ORIGIN}, subprotocols=["binary"]) as ws:
        ws.send_bytes(b"12345678")
        assert ws.receive_bytes() == b"87654321"
    thread.join(timeout=2)
    assert "runtime_retire" in events
    assert not inbox.list(owner)
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(url, headers={"Origin": ORIGIN}, subprotocols=["binary"]):
            pass
