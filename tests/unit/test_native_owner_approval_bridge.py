"""Synthetic Xpra bridge test: no live process, provider, or login."""

import sys
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux Xpra bridge")


def test_native_owner_bridge_requires_distinct_proof_and_one_time_scope():
    from fastapi.testclient import TestClient

    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.browser_approval_proof import (
        sign_browser_approval,
        sign_native_owner_approval,
    )
    from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
    from potbot.tools.x11_workspace_server import create_app
    from potbot.tools.xpra_app_sessions import XpraApplicationSupervisor

    class Server:
        workspace_id = uuid4()
        readonly_mode = True

        def environment(self):
            return {}

    class Stop:
        def is_set(self):
            return False

    class Apps:
        principal_id = uuid4()
        operator_attachment = None
        _stop = Stop()
        list_native_owner_approvals = XpraApplicationSupervisor.list_native_owner_approvals
        decide_native_owner_approval = XpraApplicationSupervisor.decide_native_owner_approval

    apps = Apps()
    actor = WorkspaceContext(Server.workspace_id, apps.principal_id)
    apps.native_owner_approvals = NativeOwnerApprovalInbox(actor)
    calls = []
    row = apps.native_owner_approvals.request(
        NativeOwnerScope(actor, uuid4(), uuid4(), "a" * 64, "example.com", ("example.com",)),
        activate=lambda grant, check: calls.append((grant, check)),
        cancel=lambda: calls.append("cancel"),
    )
    key, token = "k" * 44, "t" * 44
    origin = "http://localhost:3100"
    client = TestClient(create_app(Server(), token, origin, apps, browser_approval_key=key))
    h = {"Authorization": "Bearer " + token, "Origin": origin}
    path = "/v1/xpra/native-owner-approvals"
    assert client.get(path, headers=h).json()["items"] == [row]
    decision = "approve-opaque-host-scope"
    body = {
        "revision": row["revision"],
        "scopeSha256": row["scopeSha256"],
        "decision": decision,
        "confirm": True,
    }
    url = path + "/" + row["id"]
    issued = int(time.time())
    proof = sign_native_owner_approval(
        key, actor, row["id"], row["revision"], row["scopeSha256"], decision, issued
    )
    ph = {**h, "X-Potbot-Approval-Time": str(issued), "X-Potbot-Approval-Proof": proof}
    assert client.post(url, headers=h, json=body).status_code == 403
    assert client.post(url, headers=ph, json={**body, "scopeSha256": "b" * 64}).status_code == 403
    legacy = sign_browser_approval(
        key, actor.workspace_id, row["id"], row["revision"], "signin_approve", issued
    )
    assert (
        client.post(url, headers={**ph, "X-Potbot-Approval-Proof": legacy}, json=body).status_code
        == 403
    )
    assert not calls
    result = client.post(url, headers=ph, json=body)
    assert result.status_code == 200 and result.json()["result"]["state"] == "active"
    assert len(calls) == 1 and calls[0][0].hosts == ("example.com",)
    assert client.post(url, headers=ph, json=body).status_code == 409
    assert len(calls) == 1
