# ruff: noqa: E402
"""Home's real private HTTP route + exclusive Xpra reservation, synthetic worker."""

from __future__ import annotations

import sys
from uuid import uuid4

import pytest

if sys.platform != "linux":
    pytest.skip(
        "Xpra operator fixture requires Linux; Home client tests remain portable",
        allow_module_level=True,
    )
from fastapi.testclient import TestClient

from potbot.controller.reasoning_investigation import EvidenceGateway, ReasoningInvestigator
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    CapabilityUnavailableError,
    IndeterminateExecutionError,
    ScopeDeniedError,
)
from potbot.tools.home_browser_bridge import HomeBrowserTransport, observe_public, public_url
from potbot.tools.x11_workspace_server import WorkspaceXServer, create_app
from tests.unit.test_s40_rebased_supervisor import service

URL = "https://example.com/"
TITLE = "Example Domain"
TOKEN = "t" * 48


def fixture(tmp_path):
    host, app, agent, _ = service()
    lease = host.agent_browser_reservation(agent, app.id)["token"]
    touches = []

    def state(cmd):
        touches.append(cmd)
        return {
            "url": URL,
            "url_exact_public": True,
            "title": TITLE,
            "aria": "PRIVATE account data",
            "cookies": "SECRET",
        }

    app.browser_control.call = state
    server = WorkspaceXServer(host.workspace_id, tmp_path, readonly_mode=True)
    client = TestClient(create_app(server, TOKEN, "http://localhost:3100", host))

    def send(url, *, json, headers, **kwargs):
        assert url.startswith("http://127.0.0.1:")
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client.post("/v1/xpra/home-browser", json=json, headers=headers)

    transport = HomeBrowserTransport(
        workspace_id=host.workspace_id,
        principal_id=host.principal_id,
        agent_id=agent,
        session=app.id,
        lease=lease,
        expected=URL,
        expected_title=TITLE,
        service_token=TOKEN,
        request=send,
    )
    return host, app, agent, lease, client, transport, touches


def test_typed_private_http_route_checks_agent_lease_and_projection(tmp_path):
    host, app, agent, lease, client, transport, touches = fixture(tmp_path)
    body = {
        "workspace_id": str(host.workspace_id),
        "principal_id": str(host.principal_id),
        "agent_id": str(agent),
        "session_id": app.id,
        "operation": "observe",
        "expected_display_url": URL,
        "expected_title": TITLE,
        "grant_id": None,
    }
    endpoint = "/v1/xpra/home-browser"
    assert client.post(endpoint, json=body).status_code == 401
    headers = {"Authorization": "Bearer " + TOKEN}
    assert client.post(endpoint, json=body, headers=headers).status_code == 403
    headers["X-Potbot-Browser-Lease"] = lease
    for changes in (
        {"agent_id": str(uuid4())},
        {"principal_id": str(uuid4())},
        {"operation": "navigate"},
        {"session_id": "b" * 32},
        {"command": {"op": "role.fill"}},
    ):
        assert client.post(endpoint, json={**body, **changes}, headers=headers).status_code == 409
    assert touches == []
    assert transport.available() is True and touches == []
    with pytest.raises(ScopeDeniedError):
        transport.browser_command(app.id, {"op": "navigate", "url": URL})
    assert transport.browser_command(app.id, {"op": "state"}) == {
        "display_url_matches": True,
        "verified_title": TITLE,
    }
    assert touches == [{"op": "state"}]


@pytest.mark.parametrize(
    "raw,match,title",
    [
        ({"url": URL, "url_exact_public": False, "title": TITLE}, False, None),
        ({"url": URL, "url_exact_public": True, "title": "PRIVATE account title"}, True, None),
        (
            {"url": "https://example.com/private", "url_exact_public": True, "title": TITLE},
            False,
            None,
        ),
    ],
)
def test_no_raw_or_unapproved_title(tmp_path, raw, match, title):
    host, app, agent, lease, *_ = fixture(tmp_path)
    app.browser_control.call = lambda _: raw
    assert observe_public(
        host, agent_id=agent, session=app.id, lease=lease, expected=URL, expected_title=TITLE
    ) == {"display_url_matches": match, "verified_title": title}


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/?token=secret",
        "https://u:p@example.com/",
        "file:///private",
        "https://example.com/#secret",
        "http://example.com/",
    ],
)
def test_public_target_is_not_an_arbitrary_url(url):
    with pytest.raises(ScopeDeniedError):
        public_url(url)


def test_missing_receipt_fences_and_prevents_replay(tmp_path):
    host, app, agent, lease, client, transport, touches = fixture(tmp_path)
    fences = []
    host.fence_browser = lambda identity: fences.append(identity)
    original = transport._request

    def missing(url, **kwargs):
        if kwargs["json"]["operation"] == "observe":
            return type("Reply", (), {"status_code": 200, "content": b"{}"})()
        return original(url, **kwargs)

    transport._request = missing
    with pytest.raises(IndeterminateExecutionError):
        transport.browser_command(app.id, {"op": "state"})
    assert fences == [app.id]
    assert host.browser_leases.projection(app.id)["fenced"]
    with pytest.raises(ScopeDeniedError):
        transport.browser_command(app.id, {"op": "state"})
    assert not touches


def test_local_only_binding_rejects_external_before_dispatch(tmp_path):
    context = WorkspaceContext(uuid4(), uuid4())
    engine = ReasoningInvestigator(
        root=tmp_path, gateway_factory=lambda *_: EvidenceGateway(local_only=True)
    )
    seen = []
    with pytest.raises(CapabilityUnavailableError, match="qualified local"):
        engine.run(
            context=context,
            run_id=uuid4().hex,
            task="public verification",
            system="",
            models=[{"provider": "openai", "model": "external"}],
            options={"max_output_tokens": 128},
            invoke=lambda *a: seen.append(a),
            on_text=lambda _: None,
            emit=lambda *a, **k: None,
        )
    assert seen == []


def test_stale_worker_cannot_claim_public_url_verification(tmp_path):
    host, app, agent, lease, *_ = fixture(tmp_path)
    app.browser_control.call = lambda _: {"url": URL, "title": TITLE}
    with pytest.raises(IndeterminateExecutionError):
        observe_public(
            host, agent_id=agent, session=app.id, lease=lease, expected=URL, expected_title=TITLE
        )


def test_operator_prepare_has_independent_setup_and_one_use_navigation(tmp_path):
    host, app, agent, lease, _, _, touches = fixture(tmp_path)
    host.agent_browser_reservation(agent, app.id, "release", lease)
    launches = []
    setup_token = "s" * 48

    def authorize(value):
        if value != setup_token:
            raise ScopeDeniedError("operator setup denied")

    def launch(kind, *, agent_id):
        if agent_id != agent:
            raise ScopeDeniedError("wrong registered agent")
        launches.append(kind)
        return {"id": app.id, "state": "running"}

    host.start = launch
    server = WorkspaceXServer(host.workspace_id, tmp_path, readonly_mode=True)
    client = TestClient(
        create_app(server, TOKEN, "http://localhost:3100", host, home_browser_authorize=authorize)
    )
    gid = uuid4()
    setup = {
        "confirm": True,
        "grant_id": str(gid),
        "workspace_id": str(host.workspace_id),
        "principal_id": str(host.principal_id),
        "agent_id": str(agent),
        "expected_display_url": URL,
    }
    endpoint = "/v1/xpra/home-browser/prepare"
    assert client.post(endpoint, json=setup).status_code == 401
    headers = {"Authorization": "Bearer " + TOKEN}
    assert client.post(endpoint, json=setup, headers=headers).status_code == 403
    headers["X-Potbot-Setup-Token"] = setup_token
    assert (
        client.post(endpoint, json={**setup, "confirm": False}, headers=headers).status_code == 409
    )
    assert (
        client.post(
            endpoint,
            json={**setup, "grant_id": str(uuid4()), "agent_id": str(uuid4())},
            headers=headers,
        ).status_code
        == 409
    )
    assert launches == []
    allocated = client.post(endpoint, json=setup, headers=headers)
    assert allocated.status_code == 200
    row = allocated.json()["result"]
    assert launches == ["controlled-browser"]
    assert client.post(endpoint, json=setup, headers=headers).status_code == 409
    bridge = "/v1/xpra/home-browser"
    nav = {
        "workspace_id": str(host.workspace_id),
        "principal_id": str(host.principal_id),
        "agent_id": str(agent),
        "session_id": app.id,
        "operation": "navigate",
        "expected_display_url": URL,
        "expected_title": TITLE,
        "grant_id": str(gid),
    }
    headers["X-Potbot-Browser-Lease"] = row["lease_token"]
    assert (
        client.post(
            bridge,
            json=nav,
            headers={k: v for k, v in headers.items() if k != "X-Potbot-Setup-Token"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            bridge, json={**nav, "expected_display_url": "https://example.org/"}, headers=headers
        ).status_code
        == 409
    )
    assert touches == []
    assert client.post(bridge, json=nav, headers=headers).json()["result"] == {
        "navigation_returned": True,
        "display_url_matches": True,
    }
    assert touches == [{"op": "navigate", "url": URL}]
    assert client.post(bridge, json=nav, headers=headers).status_code == 409
    assert len(touches) == 1


def test_home_setup_requires_bearer_origin_owner_and_setup_permission():
    from types import SimpleNamespace

    from fastapi import FastAPI

    from potbot.api.ui_home_browser import register_home_browser_setup

    actor = WorkspaceContext(uuid4(), uuid4())
    called = []

    def authenticate(token):
        if token != "Bearer " + TOKEN:
            raise ScopeDeniedError("not authenticated")
        return actor

    def authorize(token):
        if token != "s" * 48:
            raise ScopeDeniedError("setup denied")

    loader = SimpleNamespace(
        actor=actor, prepare=lambda *args: called.append(args) or {"status": "granted"}
    )
    app = FastAPI()
    register_home_browser_setup(app, loader, authenticate, authorize, ("http://localhost:3100",))
    client = TestClient(app)
    endpoint = "/v1/ui/home-browser/prepare"
    headers = {
        "Authorization": "Bearer " + TOKEN,
        "Origin": "http://localhost:3100",
        "X-Potbot-Expected-Principal": str(actor.principal_id),
        "X-Potbot-Setup-Token": "s" * 48,
    }
    for key in headers:
        denied = {k: v for k, v in headers.items() if k != key}
        with pytest.raises(ScopeDeniedError):
            client.post(endpoint, json={"confirm": True}, headers=denied)
    with pytest.raises(ScopeDeniedError):
        client.post(
            endpoint, json={"confirm": True}, headers={**headers, "X-Potbot-Setup-Token": "wrong"}
        )
    assert not called
    assert client.post(endpoint, json={"confirm": True}, headers=headers).json() == {
        "status": "granted"
    }
    assert len(called) == 1
