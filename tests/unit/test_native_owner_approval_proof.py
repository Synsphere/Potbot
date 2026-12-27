"""Exact opaque-host approval proof, separate from existing approval modes."""

from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import (
    sign_browser_approval,
    sign_native_owner_approval,
    verify_native_owner_approval,
)
from tests.unit.test_ui_api_setup import headers, setup_app

KEY = "k" * 44
DECISION = "approve-opaque-host-scope"
SCOPE = "a" * 64


def test_native_proof_binds_owner_and_exact_scope():
    actor = WorkspaceContext(uuid4(), uuid4())
    identifier = uuid4().hex
    args = (KEY, actor, identifier, 0, SCOPE, DECISION, 100)
    proof = sign_native_owner_approval(*args)
    verify_native_owner_approval(*args, proof, now=100)
    for index, value in (
        (1, WorkspaceContext(actor.workspace_id, uuid4())),
        (1, WorkspaceContext(uuid4(), actor.principal_id)),
        (2, uuid4().hex),
        (3, 1),
        (4, "b" * 64),
        (5, "decline-native-owner"),
        (6, 101),
    ):
        altered = list(args)
        altered[index] = value
        with pytest.raises(ScopeDeniedError):
            verify_native_owner_approval(*altered, proof, now=100)
    with pytest.raises(ScopeDeniedError):
        verify_native_owner_approval(*args, proof, now=131)
    prior = sign_browser_approval(KEY, actor.workspace_id, identifier, 0, "signin_approve", 100)
    with pytest.raises(ScopeDeniedError):
        verify_native_owner_approval(*args, prior, now=100)


def test_native_setup_proof_requires_explicit_scope_and_operator(monkeypatch):
    client, _, _, calls = setup_app()
    monkeypatch.setenv("POTBOT_XPRA_APPROVAL_KEY", KEY)
    path = "/v1/ui/setup/native-owner-approval-proof"
    body = {
        "id": uuid4().hex,
        "revision": 0,
        "decision": DECISION,
        "scopeSha256": SCOPE,
        "confirm": True,
    }
    for bad in (
        {k: v for k, v in body.items() if k != "scopeSha256"},
        {**body, "confirm": False},
        {**body, "decision": "signin_approve"},
        {**body, "scopeSha256": "bad"},
        {**body, "revision": True},
    ):
        assert client.post(path, json=bad, headers=headers()).status_code == 403
    for unauth in (headers(admin=False), headers(origin=False), headers(workspace=False)):
        assert client.post(path, json=body, headers=unauth).status_code == 403
    accepted = client.post(path, json=body, headers=headers())
    assert accepted.status_code == 200
    value = accepted.json()
    assert set(value) == {"workspaceId", "issued", "proof"}
    verify_native_owner_approval(
        KEY, calls[-1], body["id"], 0, SCOPE, DECISION, value["issued"], value["proof"]
    )
    old = client.post("/v1/ui/setup/browser-approval-proof", json=body, headers=headers())
    assert old.status_code == 403


def test_native_owner_prepare_proof_binds_exact_owner_scope_and_target():
    from uuid import uuid4

    import pytest

    from potbot.domain.auth import WorkspaceContext
    from potbot.domain.errors import DomainError
    from potbot.tools.browser_approval_proof import (
        sign_native_owner_preparation,
        verify_native_owner_preparation,
    )

    actor = WorkspaceContext(uuid4(), uuid4())
    key = "a" * 48
    body = {
        "confirm": True,
        "workspaceId": str(actor.workspace_id),
        "principalId": str(actor.principal_id),
        "sessionId": uuid4().hex,
        "accountId": str(uuid4()),
        "taskSha256": "f" * 64,
        "primaryHost": "fixture.example",
        "hosts": ["fixture.example"],
        "url": "https://fixture.example/login",
    }
    proof = sign_native_owner_preparation(key, actor, body, 100)
    verify_native_owner_preparation(
        key, actor, dict(reversed(list(body.items()))), 100, proof, now=100
    )
    for changed in (
        {"confirm": False},
        {"principalId": str(uuid4())},
        {"accountId": str(uuid4())},
        {"sessionId": uuid4().hex},
        {"url": "https://fixture.example/other"},
        {"url": "https://fixture.example/login?token=fixture"},
        {"url": "https://other.example/login"},
        {"hosts": ["fixture.example", "other.example"]},
    ):
        with pytest.raises(DomainError):
            verify_native_owner_preparation(key, actor, {**body, **changed}, 100, proof, now=100)
    with pytest.raises(DomainError):
        verify_native_owner_preparation(key, actor, body, 100, proof, now=131)
