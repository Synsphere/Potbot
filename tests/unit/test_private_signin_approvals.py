from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_approval_proof import sign_browser_approval, verify_browser_approval
from potbot.tools.private_signin_approvals import PrivateSignInInbox


def test_private_request_has_no_authority_until_exact_approval_and_revocation():
    actor = WorkspaceContext(uuid4(), uuid4())
    inbox = PrivateSignInInbox(actor.workspace_id, actor.principal_id)
    calls = []
    row = inbox.request(
        actor=actor,
        agent=uuid4(),
        session="a" * 32,
        origin="https://fixture.example",
        account=uuid4(),
        task_sha="b" * 64,
        post_paths=("/login",),
        max_posts=1,
        read_after=True,
        activate=lambda login, approval, live: calls.append((login, approval, live)),
        cancel=lambda: calls.append("cancel"),
    )
    assert row["state"] == "pending" and not calls
    for bad in ("approve", "approve_always"):
        with pytest.raises(ScopeDeniedError):
            inbox.decide(row["id"], 0, bad)
    active = inbox.decide(row["id"], 0, "signin_approve")
    assert active["state"] == "active" and calls[0][2]() is True
    assert calls[0][1].login == calls[0][0]
    with pytest.raises(StateMismatchError):
        inbox.decide(row["id"], 0, "signin_approve")
    revoked = inbox.decide(row["id"], 1, "signin_revoke")
    assert revoked["state"] == "revoked" and calls[0][2]() is False and calls[-1] == "cancel"


def test_public_host_approval_proof_cannot_approve_signin():
    actor = WorkspaceContext(uuid4(), uuid4())
    identifier = uuid4().hex
    proof = sign_browser_approval("a" * 44, actor.workspace_id, identifier, 0, "approve", 100)
    with pytest.raises(ScopeDeniedError):
        verify_browser_approval(
            "a" * 44, actor.workspace_id, identifier, 0, "signin_approve", 100, proof, now=100
        )


def test_pending_request_pauses_original_lease_until_matching_approval():
    import time

    from potbot.controller.browser_login import LoginGrant
    from potbot.tools.browser_session_leases import BrowserSessionCoordinator

    actor = WorkspaceContext(uuid4(), uuid4())
    agent = uuid4()
    session = "a" * 32
    c = BrowserSessionCoordinator(actor.workspace_id, actor.principal_id)
    lease = c.reserve(session, owner_kind="agent", owner_id=agent)
    request_id = uuid4()
    c.mark_pending_signin_request(session, lease.token, agent_id=agent, request_id=request_id)
    with pytest.raises(ScopeDeniedError):
        with c.operation(session, lease.token):
            pytest.fail("ordinary action during pending sign-in")
    login = LoginGrant(
        uuid4(),
        actor,
        session,
        "https://fixture.example",
        uuid4(),
        "b" * 64,
        time.time() + 90,
        ("passkey",),
    )
    with pytest.raises(ScopeDeniedError):
        c.begin_private_sign_in(
            session, lease.token, agent_id=agent, grant=login, still_granted=lambda: True
        )
    assert c.begin_private_sign_in(
        session,
        lease.token,
        agent_id=agent,
        grant=login,
        still_granted=lambda: True,
        request_id=request_id,
    )


def test_controller_request_pauses_agent_and_activates_only_after_owner_decision():
    from pathlib import Path
    from types import SimpleNamespace

    from potbot.controller.browser_cogs import BrowserControlService
    from potbot.controller.browser_login import LoginResolver
    from tests.unit.test_browser_cogs_s37 import Artifacts, policy
    from tests.unit.test_s40_rebased_supervisor import service

    host, app, agent, _ = service()
    actor = WorkspaceContext(host.workspace_id, host.principal_id)
    host.private_signin_approvals = PrivateSignInInbox(actor.workspace_id, actor.principal_id)
    lease = host.browser_leases.reserve(app.id, owner_kind="agent", owner_id=agent)
    host.agent_displays.protocol_socket = lambda _: Path("fixture.sock")
    host.agent_displays.browser_gateway = SimpleNamespace(
        expired=False, policy=SimpleNamespace(hosts=("fixture.example",))
    )
    events = []

    def channel(command, **options):
        events.append(command["op"])
        if command["op"] == "auth.transport.enable":
            assert options == {"allow_private_transport": True}
            return {"status": "activated"}
        return {"url": "https://fixture.example/login"}

    app.browser_control.call = channel
    control = BrowserControlService(
        actor=actor,
        apps=host,
        artifacts=Artifacts(),
        policy=policy(),
        approved_sessions=(app.id,),
        reservations=(lease,),
        login_resolver=LoginResolver(connected=None, native=None),
    )
    row = control.request_operator_sign_in(
        app.id,
        origin="https://fixture.example",
        account=uuid4(),
        task_sha256="b" * 64,
        post_paths=("/login",),
        max_posts=1,
        read_after=True,
    )
    assert not events
    with pytest.raises(ScopeDeniedError):
        host.browser_command(app.id, {"op": "state"}, lease_token=lease.token, actor_agent_id=agent)
    result = host.decide_browser_approval(row["id"], row["revision"], "signin_approve")
    assert result["state"] == "active" and events.count("auth.transport.enable") == 1
    with pytest.raises(ScopeDeniedError):
        host.browser_command(
            app.id, {"op": "accessibility"}, lease_token=lease.token, actor_agent_id=agent
        )


def test_open_proof_cannot_be_reused_for_approval():
    actor = WorkspaceContext(uuid4(), uuid4())
    identifier = uuid4().hex
    proof = sign_browser_approval("a" * 44, actor.workspace_id, identifier, 1, "signin_open", 100)
    verify_browser_approval(
        "a" * 44, actor.workspace_id, identifier, 1, "signin_open", 100, proof, now=100
    )
    with pytest.raises(ScopeDeniedError):
        verify_browser_approval(
            "a" * 44, actor.workspace_id, identifier, 1, "signin_approve", 100, proof, now=100
        )
