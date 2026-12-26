from uuid import uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import (
    sign_private_signin_preparation,
    verify_browser_approval,
    verify_private_signin_preparation,
)
from tests.unit.test_ui_api_setup import headers, setup_app


def command():
    return {
        "confirm": True,
        "requestId": str(uuid4()),
        "agentId": None,
        "createAgent": True,
        "accountId": str(uuid4()),
        "url": "https://fixture.example.com/login",
        "task": "Read test account",
        "postPaths": [],
        "maxPosts": 0,
        "readAfterSignIn": False,
    }


def test_prepare_proof_is_not_reusable_for_other_scope_or_payload():
    key = "a" * 44
    workspace = uuid4()
    body = command()
    proof = sign_private_signin_preparation(key, workspace, body, 100)
    verify_private_signin_preparation(key, workspace, body, 100, proof, now=100)
    for altered in (
        {"url": "https://evil.example.com/"},
        {"postPaths": ["/login"], "maxPosts": 1},
        {"agentId": str(uuid4()), "createAgent": False},
        {"readAfterSignIn": True},
        {"task": "Other task"},
        {"accountId": str(uuid4())},
        {"requestId": str(uuid4())},
    ):
        with pytest.raises(ScopeDeniedError):
            verify_private_signin_preparation(
                key, workspace, {**body, **altered}, 100, proof, now=100
            )
    with pytest.raises(ScopeDeniedError):
        verify_private_signin_preparation(key, uuid4(), body, 100, proof, now=100)
    with pytest.raises(ScopeDeniedError):
        verify_private_signin_preparation(key, workspace, body, 100, proof, now=131)
    with pytest.raises(ScopeDeniedError):
        verify_browser_approval(
            key,
            workspace,
            body["requestId"].replace("-", ""),
            0,
            "signin_approve",
            100,
            proof,
            now=100,
        )


def test_host_setup_proof_requires_native_setup_authority(monkeypatch):
    client, _, _, calls = setup_app()
    key = "b" * 44
    monkeypatch.setenv("POTBOT_XPRA_APPROVAL_KEY", key)
    body = command()
    path = "/v1/ui/setup/private-signin-proof"
    assert client.post(path, json=body, headers=headers(admin=False)).status_code == 403
    assert client.post(path, json={**body, "confirm": False}, headers=headers()).status_code == 403
    response = client.post(path, json=body, headers=headers())
    assert response.status_code == 200
    value = response.json()
    assert set(value) == {"workspaceId", "issued", "proof"}
    assert value["workspaceId"] == str(calls[-1].workspace_id)
    verify_private_signin_preparation(
        key, calls[-1].workspace_id, body, value["issued"], value["proof"]
    )
