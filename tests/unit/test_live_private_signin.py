from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.live_private_signin import LivePrivateSignInPreparation
from tests.unit.test_s40_rebased_supervisor import service


@pytest.mark.parametrize("provider", [None, "google-v1"])
def test_live_private_setup_requests_without_authority_and_never_replays(monkeypatch, provider):
    host, app, agent, _ = service()
    from potbot.tools.private_signin_approvals import PrivateSignInInbox

    host.private_signin_approvals = PrivateSignInInbox(host.workspace_id, host.principal_id)
    events = []

    class Gateway:
        def __init__(self, hostname, request):
            self.policy = SimpleNamespace(hosts=(hostname,))
            self.expired = False

        def start(self):
            events.append("broker")

        def close(self):
            events.append("close")

    host.agent_displays._agent = lambda a: None if a == agent else pytest.fail("wrong agent")

    def start(kind, *, agent_id, approved_gateway, owner_control=False):
        assert owner_control is True
        assert kind == "controlled-browser" and agent_id == agent
        app.approved_gateway = approved_gateway
        events.append("start")
        return {"id": app.id, "state": "running"}

    monkeypatch.setattr(host, "start", start)

    def browser(session, cmd, **kw):
        assert (
            session == app.id
            and kw["actor_agent_id"] == agent
            and kw["allow_login"] is True
            and cmd
            == {
                "op": "navigate",
                "url": "https://fixture.example.com/login",
                "completion": "commit",
            }
        )
        events.append("navigate")
        return {
            "url": "https://fixture.example.com/login",
            "navigationCommitted": True,
            "status": 200,
        }

    real_browser = host._browser_command
    monkeypatch.setattr(host, "_browser_command", browser)
    host.agent_displays.protocol_socket = lambda _: __import__("pathlib").Path("fixture.sock")
    p = LivePrivateSignInPreparation(host, gateway_factory=Gateway)
    cmd = {
        "confirm": True,
        "requestId": str(uuid4()),
        "agentId": str(agent),
        "accountId": str(uuid4()),
        "url": "https://fixture.example.com/login",
        "task": "Retrieve test list",
        "postPaths": ["/login"],
        "maxPosts": 1,
        "readAfterSignIn": True,
    }
    if provider:
        cmd.update(identityProvider=provider, postPaths=[], maxPosts=0)
    with pytest.raises(ScopeDeniedError):
        p.prepare({**cmd, "confirm": False})
    assert events == []
    result = p.prepare(cmd)
    assert result["state"] == "pending" and events == ["broker", "start", "navigate"]
    assert host.private_signin_approvals.list() == [result]
    with pytest.raises(StateMismatchError):
        p.prepare(cmd)
    assert events == ["broker", "start", "navigate"]
    assert "token" not in result and "password" not in result
    assert app.approved_gateway.policy.hosts == ("fixture.example.com",)
    if provider:
        # This is a pending request only. The Linux gateway test checks
        # actual provider tunnel admission and sealing under owner authority.
        assert result["identityProvider"] == provider
        assert result["maxPosts"] == 0
        return
    monkeypatch.setattr(host, "_browser_command", real_browser)
    from potbot.controller.browser_login import LoginResolution, LoginResolver

    monkeypatch.setattr(
        LoginResolver, "resolve", lambda *args, **kwargs: LoginResolution("unavailable")
    )

    def channel(command, **options):
        if command["op"] == "auth.transport.enable":
            assert options == {"allow_private_transport": True}
            events.append("transport")
            return {"status": "activated"}
        return {"url": "https://fixture.example.com/login"}

    app.browser_control.call = channel
    # Only this session's disposable gateway is admitted; no global host list.
    host.agent_displays.browser_gateway = None
    approved = host.decide_browser_approval(result["id"], result["revision"], "signin_approve")
    assert approved["state"] == "active" and events[-1] == "transport"


def test_host_private_only_controller_cannot_dispatch_evidence():
    from potbot.controller.browser_cogs import BrowserControlService
    from potbot.domain.auth import WorkspaceContext

    host, app, agent, _ = service()
    actor = WorkspaceContext(host.workspace_id, host.principal_id)
    lease = host.browser_leases.reserve(app.id, owner_kind="agent", owner_id=agent)
    control = BrowserControlService(
        actor=actor,
        apps=host,
        artifacts=None,
        policy=None,
        approved_sessions=(app.id,),
        reservations=(lease,),
        private_login_only=True,
    )
    with pytest.raises(ScopeDeniedError):
        control._authorize(actor, app.id, uuid4())


def test_fresh_test_agent_requires_explicit_admission_and_host_generated_identity(monkeypatch):
    from uuid import uuid5

    from potbot.tools.private_signin_approvals import PrivateSignInInbox

    host, app, _, _ = service()
    host.private_signin_approvals = PrivateSignInInbox(host.workspace_id, host.principal_id)
    request = uuid4()
    enrolled = []

    class Gateway:
        def __init__(self, *args):
            pass

        def start(self):
            pass

        def close(self):
            pass

    expected = uuid5(host.workspace_id, "private-signin-test:" + request.hex)

    def enroll(apps, agent, gid):
        assert apps is host and agent == expected and gid == request
        enrolled.append(agent)

    # Stop after the enrollment, without starting a real browser.
    host.agent_displays._agent = lambda a: None if a == expected else pytest.fail("wrong agent")

    def stop(*args, **kwargs):
        raise StateMismatchError("fixture stop")

    monkeypatch.setattr(host, "start", stop)
    command = {
        "confirm": True,
        "requestId": str(request),
        "agentId": None,
        "createAgent": True,
        "accountId": str(uuid4()),
        "url": "https://fixture.example.com/login",
        "task": "Test",
        "postPaths": [],
        "maxPosts": 0,
        "readAfterSignIn": False,
    }
    p = LivePrivateSignInPreparation(host, gateway_factory=Gateway)
    with pytest.raises(ScopeDeniedError):
        p.prepare(command)
    assert not enrolled
    p = LivePrivateSignInPreparation(host, gateway_factory=Gateway, enroll_agent=enroll)
    with pytest.raises(ScopeDeniedError):
        p.prepare({**command, "agentId": str(uuid4())})
    assert not enrolled
    with pytest.raises(StateMismatchError, match="fixture stop"):
        p.prepare(command)
    assert enrolled == [expected]
    with pytest.raises(StateMismatchError, match="already attempted"):
        p.prepare(command)
    assert enrolled == [expected]


def test_commit_navigation_is_host_only_and_requires_exact_readonly_gateway(monkeypatch):
    from potbot.tools.xpra_browser_worker import validate_command

    url = "https://fixture.example.com/login"
    cmd = {"op": "navigate", "url": url, "completion": "commit"}
    assert validate_command({"op": "navigate", "url": url})["url"] == url
    with pytest.raises(ValueError):
        validate_command(cmd)
    assert validate_command(cmd, allow_login=True) == cmd
    for bad in (
        {**cmd, "completion": "domcontentloaded"},
        {**cmd, "url": "http://fixture.example.com/login"},
        {**cmd, "url": url + "?query=secret"},
        {**cmd, "url": url + "#fragment"},
    ):
        with pytest.raises(ValueError):
            validate_command(bad, allow_login=True)
    host, app, agent, _ = service()
    events = []
    monkeypatch.setattr(host, "_browser_command", lambda *a, **kw: events.append((a, kw)) or {})
    with pytest.raises(ScopeDeniedError):
        host.prepare_signin_navigation(app.id, url, lease_token="lease", actor_agent_id=agent)
    app.approved_gateway = SimpleNamespace(
        expired=False, policy=SimpleNamespace(hosts=("fixture.example.com",))
    )
    with pytest.raises(ScopeDeniedError):
        host.prepare_signin_navigation(
            app.id, "https://other.example/login", lease_token="lease", actor_agent_id=agent
        )
    assert not events
    host.prepare_signin_navigation(app.id, url, lease_token="lease", actor_agent_id=agent)
    assert events == [
        ((app.id, cmd), {"lease_token": "lease", "actor_agent_id": agent, "allow_login": True})
    ]
    app.authenticated_transport = object()
    with pytest.raises(ScopeDeniedError):
        host.prepare_signin_navigation(app.id, url, lease_token="lease", actor_agent_id=agent)
