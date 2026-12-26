"""Explicit private grant and worker activation; no real account."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller.browser_login import AuthenticatedTransportGrant, LoginGrant
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_https_routes import EgressDenied
from potbot.tools.xpra_browser_worker import BrowserWorker, validate_command
from tests.unit.test_s40_rebased_supervisor import service

ORIGIN = "https://fixture.example"


def test_worker_excludes_transport_from_public_and_login_commands(monkeypatch):
    from potbot.tools import xpra_browser_worker as module

    installed = []

    async def install(context, socket, token, *, policy, bound_page):
        assert context is worker.context
        assert bound_page is None  # sandbox context, not root window
        installed.append(policy)

    monkeypatch.setattr(module, "install_authenticated_https_routes", install)
    worker = BrowserWorker("playwright", False)
    worker.page = SimpleNamespace(url=ORIGIN + "/login")
    worker.context = object()
    worker._egress_config = ("fixture", "fixture")
    command = {
        "op": "auth.transport.enable",
        "approval": uuid4().hex,
        "origin": ORIGIN,
        "post_paths": ["/login"],
        "max_posts": 1,
        "expires_unix": time.time() + 90,
        "read_after_sign_in": True,
    }
    for flags in ({}, {"allow_login": True}, {"allow_private_input": True}):
        with pytest.raises(ValueError):
            validate_command(command, **flags)
    assert asyncio.run(worker.execute(command, allow_private_transport=True)) == {
        "status": "activated"
    }
    assert len(installed) == 1
    with pytest.raises(ValueError):
        asyncio.run(worker.execute(command, allow_private_transport=True))
    close = {"op": "auth.transport.finish", "approval": command["approval"], "retain_reads": True}
    assert asyncio.run(worker.execute(close, allow_private_transport=True)) == {
        "status": "read_only"
    }
    with pytest.raises(EgressDenied):
        installed[0].consume_post()
    assert installed[0].target(ORIGIN + "/account", "GET")
    assert asyncio.run(
        worker.execute({**close, "retain_reads": False}, allow_private_transport=True)
    ) == {"status": "revoked"}


def test_host_explicit_transport_grant_binds_login_and_existing_connect():
    host, app, agent, _ = service()
    lease = host.browser_leases.reserve(app.id, owner_kind="agent", owner_id=agent)
    login = LoginGrant(
        uuid4(),
        WorkspaceContext(host.workspace_id, host.principal_id),
        app.id,
        ORIGIN,
        uuid4(),
        "a" * 64,
        time.time() + 180,
        ("passkey",),
    )
    approval = AuthenticatedTransportGrant(uuid4(), login, ("/login",), 1, time.time() + 90, True)
    events = []

    def channel(command, **kwargs):
        if command["op"].startswith("auth.transport."):
            assert kwargs == {"allow_private_transport": True}
            events.append(command["op"])
            return {"status": "activated" if command["op"].endswith("enable") else "read_only"}
        return {"url": ORIGIN + "/login"}

    app.browser_control.call = channel
    host.agent_displays.protocol_socket = lambda _: Path("fixture.sock")
    handoff = host.begin_browser_private_sign_in(
        app.id, lease_token=lease.token, agent_id=agent, grant=login, still_granted=lambda: True
    )
    kw = dict(
        agent_id=agent,
        lease_token=lease.token,
        handoff=handoff,
        principal_id=host.principal_id,
        approval=approval,
        still_approved=lambda: True,
    )
    with pytest.raises(ScopeDeniedError):
        host.activate_browser_authenticated_transport(app.id, **kw)
    host.agent_displays.browser_gateway = SimpleNamespace(
        expired=False, policy=SimpleNamespace(hosts=("fixture.example",))
    )
    with pytest.raises(ScopeDeniedError):
        host.activate_browser_authenticated_transport(
            app.id, **{**kw, "still_approved": lambda: False}
        )
    host.activate_browser_authenticated_transport(app.id, **kw)
    assert events == ["auth.transport.enable"]
    host.finish_browser_authenticated_transport(
        app.id, agent_id=agent, lease_token=lease.token, handoff=handoff, verified=True
    )
    assert events[-1] == "auth.transport.finish"
