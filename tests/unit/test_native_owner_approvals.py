from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope


def setup():
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(
        owner, uuid4(), uuid4(), "a" * 64, "example.com", ("example.com", "accounts.example.com")
    )
    calls = []
    inbox = NativeOwnerApprovalInbox(owner)
    row = inbox.request(
        scope,
        activate=lambda grant, check: calls.append((grant, check)),
        cancel=lambda: calls.append("cancel"),
    )
    return owner, scope, inbox, row, calls


def decide(inbox, owner, row, decision="approve-opaque-host-scope"):
    return inbox.decide(owner, row["id"], row["revision"], row["scopeSha256"], decision)


def test_no_authority_before_explicit_consent():
    owner, scope, inbox, row, calls = setup()
    assert row["hosts"] == list(scope.hosts)
    assert row["opaqueTls"] and not row["pathAndMethodRestrictions"]
    assert not row["agentAccess"] and not row["remember"]
    assert not calls
    assert inbox.list(owner) == [row]
    with pytest.raises(ScopeDeniedError):
        decide(inbox, owner, row, "signin_approve")
    assert not calls


def test_exact_scope_and_owner_and_revision():
    owner, _, inbox, row, calls = setup()
    with pytest.raises(ScopeDeniedError):
        decide(inbox, WorkspaceContext(owner.workspace_id, uuid4()), row)
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, {**row, "scopeSha256": "b" * 64})
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, {**row, "revision": 1})
    assert not calls
    active = decide(inbox, owner, row)
    assert active["state"] == "active"
    grant, check = calls[0]
    assert grant.hosts == tuple(row["hosts"])
    assert check()
    assert "gatewayToken" not in active
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, row)
    revoked = decide(inbox, owner, active, "revoke-native-owner")
    assert revoked["state"] == "revoked"
    assert calls[-1] == "cancel" and not check()


def test_expiry(monkeypatch):
    import potbot.tools.native_owner_approvals as approvals

    owner, _, inbox, row, calls = setup()
    monkeypatch.setattr(approvals.time, "time", lambda: row["expiresAt"] + 1)
    assert not inbox.list(owner)
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, row)
    assert not calls


def test_decline_and_session_reuse():
    owner, scope, inbox, row, calls = setup()
    assert decide(inbox, owner, row, "decline-native-owner")["state"] == "declined"
    assert not calls
    with pytest.raises(StateMismatchError):
        inbox.request(scope, activate=lambda *_: None, cancel=lambda: None)
    with pytest.raises(ScopeDeniedError):
        inbox.request(
            replace(scope, actor=WorkspaceContext(uuid4(), uuid4())),
            activate=lambda *_: None,
            cancel=lambda: None,
        )


def test_failed_activation_cancels_and_cannot_replay():
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(owner, uuid4(), uuid4(), "a" * 64, "example.com", ("example.com",))
    inbox = NativeOwnerApprovalInbox(owner)
    cancelled = []

    def fail(*_):
        raise RuntimeError("private diagnostics")

    row = inbox.request(scope, activate=fail, cancel=lambda: cancelled.append(True))
    with pytest.raises(StateMismatchError, match="do not replay"):
        decide(inbox, owner, row)
    assert cancelled == [True]
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, row)


def test_concurrent_revoke_fences_activation():
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(owner, uuid4(), uuid4(), "a" * 64, "example.com", ("example.com",))
    inbox = NativeOwnerApprovalInbox(owner)
    cancelled = []

    def activate(grant, check):
        assert check()
        (activating,) = inbox.list(owner)
        decide(inbox, owner, activating, "revoke-native-owner")
        assert not check()

    row = inbox.request(scope, activate=activate, cancel=lambda: cancelled.append(True))
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, row)
    assert cancelled and not inbox.list(owner)
