"""S40+S14 integration contracts. Tests do NOT claim live kernel/Xpra qualification."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError, StateMismatchError
from potbot.tools.browser_session_leases import BrowserSessionCoordinator
from potbot.tools.xpra_app_sessions import AppRecipe, XpraApplicationSupervisor, _App


class FakeProcess:
    pid = 98765432

    def __init__(self, exited=False):
        self.exit = 0 if exited else None

    def poll(self):
        return self.exit


class FakeChannel:
    def __init__(self):
        self.commands = []

    def call(self, command):
        self.commands.append(command)
        return {"aria": "- button: Save"}

    def confirm_startup(self, *, timeout, healthy):
        assert timeout > 0 and healthy()
        return {"schema": "potbot-browser-startup/v1", "status": "ready"}

    def close(self):
        pass


def service(*, exited=False):
    workspace, principal, agent = uuid4(), uuid4(), uuid4()
    session = "a" * 32
    app = _App(
        session,
        AppRecipe("controlled-browser", "Browser", ("/usr/bin/python3",)),
        FakeProcess(exited),
        "image-pin",
    )
    app.agent_id = agent
    app.browser_control = FakeChannel()
    app.detached = False
    supervisor = object.__new__(XpraApplicationSupervisor)
    supervisor.workspace_id = workspace
    supervisor.principal_id = principal
    supervisor._lock = threading.RLock()
    supervisor._guard = SimpleNamespace(fenced=False)
    supervisor._apps = {session: app}
    supervisor._group_ids = {session}
    supervisor._stop = threading.Event()
    supervisor.operator_attachment = None
    supervisor.ai_monitor = None
    supervisor.gui_audit_factory = None
    supervisor.browser_leases = BrowserSessionCoordinator(workspace, principal)
    supervisor._browser_route = None
    supervisor.backend = SimpleNamespace(browser_gateway=None)
    retired = []
    supervisor.agent_displays = SimpleNamespace(
        environment=lambda value: {"DISPLAY": ":477"},
        retire=lambda value, **opts: retired.append((value, opts)),
        stop_all=lambda: retired.append(("all", {})),
    )
    return supervisor, app, agent, retired


def test_private_agent_session_is_hidden_from_operator_ui():
    host, app, agent, _ = service()
    assert app.view().document()["kind"] == "agent-browser"
    assert host.list_sessions() == []
    assert host._get(app.id) is app  # still available to trusted host control plane
    with pytest.raises(ScopeDeniedError):
        host.attach(app.id)
    with pytest.raises(ScopeDeniedError):
        host.detach(app.id)
    with pytest.raises(ScopeDeniedError):
        host.terminate(app.id)
    with pytest.raises(CapabilityUnavailableError):
        host.browser_reservation(app.id, "acquire")


def test_agent_lease_scopes_session_and_verified_agent_identity():
    host, app, agent, _ = service()
    ticket = host.agent_browser_reservation(agent, app.id)["token"]
    with pytest.raises(ScopeDeniedError):
        host.browser_command(app.id, {"op": "accessibility"}, lease_token=ticket)
    with pytest.raises(ScopeDeniedError):
        host.browser_command(
            app.id, {"op": "accessibility"}, lease_token=ticket, actor_agent_id=uuid4()
        )
    data = host.browser_command(
        app.id, {"op": "accessibility"}, lease_token=ticket, actor_agent_id=agent
    )
    assert data["aria"] == "- button: Save"
    assert len(app.browser_control.commands) == 1
    host.agent_browser_reservation(agent, app.id, "release", ticket)
    with pytest.raises(ScopeDeniedError):
        host.browser_command(
            app.id, {"op": "accessibility"}, lease_token=ticket, actor_agent_id=agent
        )


def test_private_xpra_retirement_requires_confirmed_stop():
    host, app, agent, retired = service()
    host._retire_agent_display(app)
    assert not retired
    assert app.indeterminate
    with pytest.raises(StateMismatchError):
        host._close_agent_displays()
    app.process.exit = 0
    host._retire_agent_display(app)
    assert retired == [(agent, {"process_stopped": True})]
    host._close_agent_displays()
    assert retired[-1] == ("all", {})


def test_historical_app_never_retires_replacement_display():
    host, old, agent, retired = service(exited=True)
    host._retire_agent_display(old)
    replacement = _App("b" * 32, old.recipe, FakeProcess(), "new-image")
    replacement.agent_id = agent
    host._apps[replacement.id] = replacement
    # Both start() and the watcher revisit retained stopped applications.
    for _ in range(3):
        host._retire_agent_display(old)
    assert retired == [(agent, {"process_stopped": True})]
    assert old.agent_cleanup_complete
    assert replacement.process.poll() is None
    assert not replacement.indeterminate
    replacement.process.exit = 0
    host._retire_agent_display(replacement)
    assert len(retired) == 2
    assert replacement.agent_cleanup_complete


def test_failed_reservation_retirement_does_not_repeat_display_retirement():
    host, old, agent, retired = service(exited=True)
    attempts = []
    original = host.browser_leases.retired

    def retire(session, **kwargs):
        attempts.append(session)
        if len(attempts) == 1:
            raise StateMismatchError("browser command remains in flight")
        original(session, **kwargs)

    host.browser_leases.retired = retire
    host._retire_agent_display(old)
    assert old.agent_display_retired and not old.agent_cleanup_complete
    assert old.indeterminate
    host._retire_agent_display(old)
    assert old.agent_cleanup_complete
    assert attempts == [old.id, old.id]
    assert retired == [(agent, {"process_stopped": True})]


def test_unconfirmed_retirement_cannot_remove_live_replacement():
    host, old, agent, retired = service(exited=True)
    replacement = _App("b" * 32, old.recipe, FakeProcess(), "new-image")
    replacement.agent_id = agent
    host._apps[replacement.id] = replacement
    host._retire_agent_display(old)
    assert not retired
    assert old.indeterminate and not old.agent_cleanup_complete
    assert replacement.process.poll() is None


def test_unreconciled_agent_blocks_new_admission():
    host, old, agent, retired = service(exited=True)
    old.audit = SimpleNamespace(finish=lambda **_: False)
    host.recipes = {"controlled-browser": old.recipe}
    host._settle = lambda: None
    with pytest.raises(StateMismatchError, match="unreconciled private browser"):
        host.start("controlled-browser", agent_id=agent)
    assert not retired
    assert old.audit_complete is False
    assert not old.agent_cleanup_complete


def test_agent_launch_uses_private_pool_not_shared_xpra(monkeypatch):
    from tests.fixtures.isolated_process import simulated_launch

    host, app, agent, _retired = service(exited=True)
    host._apps = {}
    host._group_ids = set()
    host.max_apps = 4
    host._settle = lambda: None
    called = []
    host.agent_displays.prepare = lambda agent_id, **options: (
        called.append((agent_id, options))
        or simulated_launch(options["argv"], options["status_fd"])
    )
    host.backend = SimpleNamespace(
        server=SimpleNamespace(environment=lambda: {"DISPLAY": ":411"}),
        prepare=lambda **_: (_ for _ in ()).throw(AssertionError("shared Xpra")),
        runtime=SimpleNamespace(image_digest="a" * 64),
    )
    host.recipes = {"controlled-browser": app.recipe}
    host.popen = lambda *args, **kwargs: FakeProcess()
    monkeypatch.setattr(
        "potbot.tools.xpra_browser_control.BrowserControlChannel", lambda process: FakeChannel()
    )
    launched = host.start("controlled-browser", agent_id=agent)
    assert launched["kind"] == "agent-browser"
    assert len(called) == 1 and called[0][0] == agent
    assert host._apps[launched["id"]].agent_id == agent
    with pytest.raises(ScopeDeniedError):
        host.start("terminal", agent_id=agent)


def test_legacy_operator_session_still_allowed():
    host, app, _agent, _ = service()
    app.agent_id = None
    host.agent_displays = None
    assert host.list_sessions()[0]["kind"] == "controlled-browser"
    token = host.browser_reservation(app.id, "acquire")["token"]
    assert host.browser_command(app.id, {"op": "state"}, lease_token=token) == {
        "aria": "- button: Save"
    }


def test_host_only_clean_agent_stop_and_reattachment_inventory():
    host, app, agent, _ = service()
    assert host.agent_sessions(agent)[0]["id"] == app.id
    assert host.agent_sessions(uuid4()) == []
    with pytest.raises(ScopeDeniedError):
        host.terminate_agent_browser(uuid4(), app.id)
    host._terminate = lambda current, **kwargs: setattr(current.process, "exit", 0)
    host._settle = lambda: None
    stopped = host.terminate_agent_browser(agent, app.id)
    assert stopped["state"] == "exited"


def test_supervisor_private_sign_in_blocks_all_ordinary_agent_rpc():
    import time

    from potbot.controller.browser_login import LoginGrant
    from potbot.domain.auth import WorkspaceContext

    host, app, agent, _ = service()
    ticket = host.agent_browser_reservation(agent, app.id)["token"]
    actor = WorkspaceContext(host.workspace_id, host.principal_id)
    grant = LoginGrant(
        uuid4(),
        actor,
        app.id,
        "https://login.example.com",
        uuid4(),
        "a" * 64,
        time.time() + 300,
        ("passkey",),
    )
    active = [True]

    def private_channel(command, *, allow_login=False):
        assert allow_login
        app.browser_control.commands.append(command)
        return {"url": grant.origin + "/login"}

    app.browser_control.call = private_channel
    handoff = host.begin_browser_private_sign_in(
        app.id,
        lease_token=ticket,
        agent_id=agent,
        grant=grant,
        still_granted=lambda: active[0],
    )
    for op in ("state", "accessibility", "sample"):
        with pytest.raises(ScopeDeniedError):
            host.browser_command(app.id, {"op": op}, lease_token=ticket, actor_agent_id=agent)
    for wrong in (None, uuid4()):
        with pytest.raises(ScopeDeniedError):
            host.browser_login_command(
                app.id,
                {"op": "state"},
                lease_token=ticket,
                actor_agent_id=agent,
                private_handoff=wrong,
            )
    assert not app.browser_control.commands
    assert (
        host.browser_login_command(
            app.id,
            {"op": "state"},
            lease_token=ticket,
            actor_agent_id=agent,
            private_handoff=handoff,
        )["url"]
        == grant.origin + "/login"
    )
    active[0] = False
    with pytest.raises(ScopeDeniedError):
        host.browser_login_command(
            app.id,
            {"op": "state"},
            lease_token=ticket,
            actor_agent_id=agent,
            private_handoff=handoff,
        )
    assert len(app.browser_control.commands) == 1


def test_controller_private_sign_in_requires_real_supervisor_fence_and_closure():
    import time

    from potbot.controller.browser_cogs import BrowserControlService
    from potbot.controller.browser_login import LoginGrant, LoginResolver
    from potbot.domain.auth import WorkspaceContext
    from tests.unit.test_browser_cogs_s37 import Artifacts, policy
    from tests.unit.test_browser_login import Browser

    host, app, agent, _ = service()
    lease = host.browser_leases.reserve(app.id, owner_kind="agent", owner_id=agent)
    actor = WorkspaceContext(host.workspace_id, host.principal_id)
    grant = LoginGrant(
        uuid4(),
        actor,
        app.id,
        "https://login.example.com",
        uuid4(),
        "b" * 64,
        time.time() + 300,
        ("passkey",),
    )

    def channel(command, *, allow_login=False):
        app.browser_control.commands.append(command)
        return {"url": grant.origin + "/login"}

    app.browser_control.call = channel
    control = BrowserControlService(
        actor=actor,
        apps=host,
        artifacts=Artifacts(),
        policy=policy(),
        approved_sessions=(app.id,),
        reservations=(lease,),
        login_resolver=LoginResolver(connected=Browser(("passkey",), "verified"), native=None),
    )
    result = control.resolve_login_gate(
        "login",
        grant,
        actor=actor,
        task_sha256=grant.task_sha256,
        still_granted=lambda: True,
    )
    assert result.status == "verification_required"
    with pytest.raises(ScopeDeniedError):
        host.browser_command(app.id, {"op": "state"}, lease_token=lease.token, actor_agent_id=agent)
    with pytest.raises(ScopeDeniedError):
        control.reconcile_login(grant, actor=actor, independently_verified=lambda: True)
    with pytest.raises(ScopeDeniedError):
        control.reconcile_login(
            grant,
            actor=actor,
            independently_verified=lambda: True,
            private_input_closed=lambda: False,
        )
    control.reconcile_login(
        grant,
        actor=actor,
        independently_verified=lambda: True,
        private_input_closed=lambda: True,
    )
    assert host.browser_command(
        app.id, {"op": "state"}, lease_token=lease.token, actor_agent_id=agent
    )


def test_private_xpra_stream_scope_uses_same_session_and_fresh_origin(tmp_path):
    import time

    from potbot.controller.browser_login import LoginGrant
    from potbot.domain.auth import WorkspaceContext

    host, app, agent, _ = service()
    token = host.agent_browser_reservation(agent, app.id)["token"]
    grant = LoginGrant(
        uuid4(),
        WorkspaceContext(host.workspace_id, host.principal_id),
        app.id,
        "https://login.example.com",
        uuid4(),
        "a" * 64,
        time.time() + 300,
        ("passkey",),
    )
    url = [grant.origin + "/login?private=never-return-to-ui"]
    app.browser_control.call = lambda command, **kwargs: {"url": url[0]}
    host.agent_displays.protocol_socket = lambda actual: tmp_path / "same-stream.sock"
    handoff = host.begin_browser_private_sign_in(
        app.id,
        lease_token=token,
        agent_id=agent,
        grant=grant,
        still_granted=lambda: True,
    )
    kwargs = dict(lease_token=token, handoff=handoff, principal_id=host.principal_id)
    assert host.private_agent_stream_socket(agent, app.id, **kwargs) == (
        tmp_path / "same-stream.sock",
        grant.origin,
    )
    viewer = host.register_private_agent_stream(agent, app.id, **kwargs)
    assert host.private_agent_stream_live(agent, app.id, viewer, **kwargs)
    with pytest.raises(ScopeDeniedError):
        host.agent_stream_socket(agent, app.id)
    url[0] = "https://other.example.com/login"
    assert not host.private_agent_stream_live(agent, app.id, viewer, **kwargs)
    host.close_private_agent_stream(app.id, handoff, viewer)


def test_private_operator_input_never_uses_syn_route_or_ordinary_api(tmp_path):
    import time

    from potbot.controller.browser_login import LoginGrant
    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.xpra_browser_worker import HOST_PRIVATE_INPUT

    host, app, agent, _ = service()
    token = host.agent_browser_reservation(agent, app.id)["token"]
    grant = LoginGrant(
        uuid4(),
        WorkspaceContext(host.workspace_id, host.principal_id),
        app.id,
        "https://login.example.com",
        uuid4(),
        "a" * 64,
        time.time() + 300,
        ("passkey",),
    )
    private_events = []

    def channel(command, **options):
        if command["op"] == HOST_PRIVATE_INPUT:
            assert options == {"allow_private_input": True}
            private_events.append(command["event"]["kind"])
            return {"status": "sent"}
        return {"url": grant.origin + "/login"}

    app.browser_control.call = channel
    host.agent_displays.protocol_socket = lambda actual: tmp_path / "same.sock"
    handoff = host.begin_browser_private_sign_in(
        app.id,
        lease_token=token,
        agent_id=agent,
        grant=grant,
        still_granted=lambda: True,
    )
    kwargs = dict(lease_token=token, handoff=handoff, principal_id=host.principal_id)
    viewer = host.register_private_agent_stream(agent, app.id, **kwargs)
    event = {"kind": "text", "text": "fixture-only"}
    with pytest.raises(ScopeDeniedError):
        host.private_operator_browser_input(agent, app.id, uuid4(), event, **kwargs)
    assert not private_events
    assert host.private_operator_browser_input(agent, app.id, viewer, event, **kwargs) == {
        "status": "sent"
    }
    assert private_events == ["text"]
    host.close_private_agent_stream(app.id, handoff, viewer)
    with pytest.raises(ScopeDeniedError):
        host.private_operator_browser_input(agent, app.id, viewer, event, **kwargs)


def test_managed_agent_launch_passes_scoped_worker_flag_before_dispatch(monkeypatch, caplog):
    host, app, agent, _ = service(exited=True)
    host._apps = {}
    host._group_ids = set()
    host.max_apps = 4
    host._settle = lambda: None
    host.backend = SimpleNamespace(
        server=SimpleNamespace(environment=lambda: {"DISPLAY": ":410"}),
        runtime=SimpleNamespace(image_digest="a" * 64),
        scoped_worker=True,
    )
    host.recipes = {"controlled-browser": app.recipe}
    called = []

    def prepare(agent_id, **kwargs):
        called.append(kwargs)
        assert agent_id == agent
        raise StateMismatchError("fixture pre-dispatch stop")

    host.agent_displays.prepare = prepare
    host.popen = lambda *args, **kwargs: pytest.fail("must not dispatch")
    with pytest.raises(StateMismatchError, match="fixture pre-dispatch stop"):
        host.start("controlled-browser", agent_id=agent)
    assert called[0]["scoped_worker"] is True
    assert "private-agent-mount-admission" in caplog.text
    assert "fixture pre-dispatch stop" not in caplog.text


def test_owner_interactive_session_never_gets_ordinary_view():
    host, app, agent, _ = service()
    app.owner_control = True
    host.backend.server = SimpleNamespace(readonly_mode=True)
    host.agent_displays.protocol_socket = lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("must not expose socket")
    )
    assert host.agent_display_inventory() == []
    with pytest.raises(ScopeDeniedError):
        host.agent_stream_socket(agent, app.id)
    with pytest.raises(ScopeDeniedError):
        host.start("controlled-browser", agent_id=agent, owner_control=True)
