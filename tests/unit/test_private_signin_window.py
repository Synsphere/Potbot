from pathlib import Path
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.agent_xpra_streams import AgentStreamBinding, AgentXpraTicketAuthority
from potbot.tools.private_signin_approvals import PrivateSignInInbox
from tests.unit.test_agent_xpra_streams_s41 import FakeApps, FakeServer


def test_private_window_only_after_approval_and_one_use_revision():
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
        read_after=False,
        activate=lambda *args: None,
        cancel=lambda: None,
        open_window=lambda authority: calls.append(authority) or {"ticket": "fixture"},
    )
    with pytest.raises(StateMismatchError):
        inbox.open_private_window(row["id"], 0, object())
    inbox.decide(row["id"], 0, "signin_approve")
    authority = object()
    result = inbox.open_private_window(row["id"], 1, authority)
    assert result["revision"] == 2 and calls == [authority]
    with pytest.raises(StateMismatchError):
        inbox.open_private_window(row["id"], 1, authority)
    inbox.decide(row["id"], 2, "signin_revoke")
    with pytest.raises(StateMismatchError):
        inbox.open_private_window(row["id"], 3, authority)


def test_private_input_capability_only_while_bound_relay_is_live(monkeypatch):
    wid, agent, session = uuid4(), uuid4(), "a" * 32
    apps = FakeApps(wid, agent, session, Path("fixture.socket"))
    apps.principal_id = uuid4()
    auth = AgentXpraTicketAuthority(FakeServer(wid), apps)
    calls = []

    def binding(a, s, private=None):
        return AgentStreamBinding(a, s, apps.path, 1, 2, 3, private=private)

    monkeypatch.setattr(auth, "_binding", binding)
    apps.register_private_agent_stream = lambda *a, **k: uuid4()
    apps.private_agent_stream_live = lambda *a, **k: apps.running
    apps.close_private_agent_stream = lambda *a: None
    apps.private_operator_browser_input = lambda *a, **k: calls.append((a, k)) or {"status": "sent"}
    pub = auth.issue(agent, session)
    assert "inputToken" not in pub
    private = auth.issue_private(
        agent, session, handoff=uuid4(), principal_id=apps.principal_id, lease_token="a" * 43
    )
    token = private["inputToken"]
    assert token != private["ticket"]
    event = {"kind": "key", "key": "Tab"}
    with pytest.raises(ScopeDeniedError):
        auth.private_input(token, event)
    selected = auth.consume(private["ticket"])
    with pytest.raises(ScopeDeniedError):
        auth.private_input(token, event)
    auth.activate_input(selected)
    assert auth.private_input(token, event) == {"status": "sent"}
    assert calls[0][0] == (agent, session, selected.viewer, event)
    auth.disable_input(selected)
    with pytest.raises(ScopeDeniedError):
        auth.private_input(token, event)
    auth.activate_input(selected)
    auth.release(selected)
    with pytest.raises(ScopeDeniedError):
        auth.private_input(token, event)
    assert len(calls) == 1
