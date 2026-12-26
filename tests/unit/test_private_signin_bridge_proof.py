from __future__ import annotations

import sys
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires native Xpra Linux bridge")


def test_bridge_verifies_host_proof_before_preparation(monkeypatch):
    from fastapi.testclient import TestClient
    from tests.unit.test_private_signin_host_proof import command

    from potbot.tools.browser_approval_proof import sign_private_signin_preparation
    from potbot.tools.live_private_signin import LivePrivateSignInPreparation
    from potbot.tools.x11_workspace_server import create_app

    class Server:
        workspace_id = uuid4()
        readonly_mode = True

        def environment(self):
            return {}

    class Apps:
        pass

    calls = []
    monkeypatch.setattr(
        LivePrivateSignInPreparation,
        "prepare",
        lambda self, body: calls.append(body) or {"state": "pending"},
    )
    key = "k" * 44
    token = "t" * 44
    origin = "http://localhost:3100"
    client = TestClient(
        create_app(
            Server(),
            token,
            origin,
            Apps(),
            browser_approval_key=key,
            home_browser_authorize=lambda *a: pytest.fail(
                "guest must not request native setup credential"
            ),
        )
    )
    body = command()
    path = "/v1/xpra/private-signin/prepare"
    issued = int(time.time())
    h = {"Authorization": "Bearer " + token, "Origin": origin}
    assert (
        client.post(path, headers={**h, "X-Potbot-Setup-Token": "unused"}, json=body).status_code
        == 403
    )
    proof = sign_private_signin_preparation(key, Server.workspace_id, body, issued)
    h.update({"X-Potbot-Approval-Time": str(issued), "X-Potbot-Approval-Proof": proof})
    assert (
        client.post(path, headers=h, json={**body, "url": "https://wrong.example.com/"}).status_code
        == 403
    )
    assert not calls
    response = client.post(path, headers=h, json=body)
    assert response.status_code == 200 and calls == [body]
