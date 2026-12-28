"""Rendered same-browser login fixture; not qualification of live Xpra or web egress."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs
from uuid import uuid4

import pytest

from potbot.controller.browser_cogs import BrowserControlService
from potbot.controller.browser_login import AuthenticatedTransportGrant, LoginGrant, LoginResolver
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_https_routes import (
    EgressDenied,
    RoutedResponse,
    install_authenticated_https_routes,
    install_https_routes,
)
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.xpra_browser_worker import BrowserWorker
from tests.unit.test_s40_rebased_supervisor import service

pytestmark = pytest.mark.skipif(
    os.environ.get("POTBOT_RUN_PRIVATE_SIGNIN_JOURNEY") != "1",
    reason="explicit disposable rendered sign-in fixture not requested",
)
ORIGIN = "https://potbot-sign-in.invalid"
HTML = """<!doctype html><title>Disposable login</title>
<form action="/session" method="post">
<label for="account">Account</label><input name="account" id="account">
<label for="password">Password</label><input type="password" name="password" id="password">
<button type="submit">Sign in</button></form>"""
ACCOUNT = "fixture-account"


class PrivateArtifacts:
    def __init__(self):
        self.records = {}

    def put(self, *args, **kwargs):
        raise AssertionError("private login may not publish evidence")


class FixtureServer:
    """Local test request handler, accepts exactly the randomized fixture password."""

    def __init__(self):
        self.password = secrets.token_urlsafe(24)
        self.session = secrets.token_urlsafe(32)
        self.posts = 0
        self.accepted = 0
        self.authenticated_reads = 0
        self.denied = 0

    def fetch(self, url, method, *, policy, headers, body, **_):
        policy.target(url, method)
        if url == ORIGIN + "/login" and method == "GET":
            return RoutedResponse(200, {"content-type": "text/html"}, HTML.encode())
        if url == ORIGIN + "/session" and method == "POST":
            policy.consume_post()
            self.posts += 1
            fields = parse_qs(body.decode(), strict_parsing=True)
            if fields.get("account") != [ACCOUNT] or fields.get("password") != [self.password]:
                self.denied += 1
                return RoutedResponse(401, {}, b"Denied")
            self.accepted += 1
            return RoutedResponse(
                200,
                {
                    "content-type": "text/html",
                    "set-cookie": f"fixture_session={self.session}; Secure; HttpOnly; SameSite=Strict; Path=/",
                },
                b"<title>Signed in</title><h1>Fixture account authenticated</h1>",
            )
        if url == ORIGIN + "/account" and method == "GET":
            if not secrets.compare_digest(
                headers.get("cookie", ""), "fixture_session=" + self.session
            ):
                self.denied += 1
                return RoutedResponse(401, {}, b"Denied")
            self.authenticated_reads += 1
            return RoutedResponse(
                200, {"content-type": "application/json"}, json.dumps({"account": ACCOUNT}).encode()
            )
        raise EgressDenied("fixture denied")


async def rendered_journey():
    from playwright.async_api import async_playwright

    server = FixtureServer()
    worker = BrowserWorker("playwright", False)
    async with async_playwright() as pw:
        worker.browser = await pw.chromium.launch(
            headless=True, args=["--disable-gpu", "--disable-background-networking"]
        )
        try:
            # Negatively test the actual current production route policy.
            denied_context = await worker.browser.new_context(service_workers="block")
            fetches = []

            def public_fetch(url, method, **_):
                fetches.append((url, method))
                if url == ORIGIN + "/login" and method == "GET":
                    return RoutedResponse(200, {"content-type": "text/html"}, HTML.encode())
                raise AssertionError("public broker received a forbidden request")

            await install_https_routes(
                denied_context, "fixture-socket", "fixture-token", fetch=public_fetch
            )
            blocked_page = await denied_context.new_page()
            await blocked_page.goto(ORIGIN + "/login")
            await blocked_page.locator("#account").fill(ACCOUNT)
            await blocked_page.locator("#password").fill(server.password)
            failed = blocked_page.expect_event(
                "requestfailed", predicate=lambda r: r.method == "POST"
            )
            async with failed:
                await blocked_page.locator("button").click(no_wait_after=True)
            assert all(method == "GET" for _, method in fetches)
            assert not await denied_context.cookies()
            await denied_context.close()

            # Positive test with an explicitly test-only authenticated route.
            # The production gateway remains unchanged and is NOT qualified.
            worker.context = await worker.browser.new_context(
                viewport={"width": 1280, "height": 800},
                service_workers="block",
                accept_downloads=False,
            )
            worker._egress_config = ("fixture-socket", "fixture-token")
            await install_https_routes(worker.context, *worker._egress_config, fetch=public_fetch)
            worker.page = await worker.context.new_page()
            worker.cdp = await worker.context.new_cdp_session(worker.page)
            await worker.cdp.send("DOM.enable")
            await worker.cdp.send("Accessibility.enable")
            await worker.page.goto(ORIGIN + "/login")
            loop = asyncio.get_running_loop()
            host, app, agent, _ = service()
            host.agent_displays.protocol_socket = lambda _: Path("fixture-only.sock")
            host.agent_displays.browser_gateway = SimpleNamespace(
                expired=False, policy=SimpleNamespace(hosts=("potbot-sign-in.invalid",))
            )

            def channel(command, **options):
                # Real worker and Chromium; only launch/Xpra transport is simulated.
                future = asyncio.run_coroutine_threadsafe(worker.execute(command, **options), loop)
                return future.result(timeout=20)

            app.browser_control.call = channel
            actor = WorkspaceContext(host.workspace_id, host.principal_id)
            lease = host.browser_leases.reserve(app.id, owner_kind="agent", owner_id=agent)
            account_id = uuid4()
            grant = LoginGrant(
                uuid4(),
                actor,
                app.id,
                ORIGIN,
                account_id,
                "9" * 64,
                time.time() + 300,
                ("passkey",),
            )
            artifacts = PrivateArtifacts()
            control = BrowserControlService(
                actor=actor,
                apps=host,
                artifacts=artifacts,
                policy=ExecutionPolicy("f" * 64, "f" * 64, "f" * 64, "fixture-v1"),
                approved_sessions=(app.id,),
                reservations=(lease,),
                login_resolver=LoginResolver(connected=None, native=None),
            )
            outcome = await asyncio.to_thread(
                control.resolve_login_gate,
                "login",
                grant,
                actor=actor,
                task_sha256=grant.task_sha256,
                still_granted=lambda: True,
            )
            assert outcome.status == "unavailable"  # owner handoff required
            handoff = control._login_handoffs[app.id]
            kw = dict(lease_token=lease.token, handoff=handoff, principal_id=host.principal_id)
            with pytest.raises(ScopeDeniedError):
                await asyncio.to_thread(
                    host.browser_command,
                    app.id,
                    {"op": "accessibility"},
                    lease_token=lease.token,
                    actor_agent_id=agent,
                )

            async def fixture_install(context, socket, token, *, policy, bound_page):
                await install_authenticated_https_routes(
                    context, socket, token, policy=policy, fetch=server.fetch, bound_page=bound_page
                )

            approval = AuthenticatedTransportGrant(
                uuid4(), grant, ("/session",), 1, time.time() + 120, True
            )
            with patch(
                "potbot.tools.xpra_browser_worker.install_authenticated_https_routes",
                fixture_install,
            ):
                await asyncio.to_thread(
                    host.activate_browser_authenticated_transport,
                    app.id,
                    agent_id=agent,
                    approval=approval,
                    still_approved=lambda: True,
                    **kw,
                )
            viewer = await asyncio.to_thread(
                host.register_private_agent_stream, agent, app.id, **kw
            )

            async def private(event):
                assert await asyncio.to_thread(
                    host.private_operator_browser_input, agent, app.id, viewer, event, **kw
                ) == {"status": "sent"}

            async def click(selector):
                box = await worker.page.locator(selector).bounding_box()
                assert box is not None
                await private(
                    {
                        "kind": "click",
                        "x": box["x"] + box["width"] / 2,
                        "y": box["y"] + box["height"] / 2,
                    }
                )

            # Pre-auth account route denies access in this actual browser.
            assert await worker.page.evaluate("async () => (await fetch('/account')).status") == 401
            await click("#account")
            await private({"kind": "text", "text": ACCOUNT})
            await private({"kind": "key", "key": "Tab"})
            await private({"kind": "text", "text": server.password})
            await click("button")
            await worker.page.wait_for_url(ORIGIN + "/session", timeout=10000)
            assert server.posts == server.accepted == 1
            # Independently verify actual authenticated browser request, not the
            # DOM title or user's claim. No session token is written to evidence.
            verified = await worker.page.evaluate(
                "async () => {const r=await fetch('/account');return r.ok && "
                "(await r.json()).account==='fixture-account'}"
            )
            assert verified is True and server.authenticated_reads == 1
            with pytest.raises(ScopeDeniedError):
                await asyncio.to_thread(
                    control.reconcile_login,
                    grant,
                    actor=actor,
                    independently_verified=lambda: verified,
                    private_input_closed=lambda: True,
                )
            host.close_private_agent_stream(app.id, handoff, viewer)
            await asyncio.to_thread(
                control.reconcile_login,
                grant,
                actor=actor,
                independently_verified=lambda: verified,
                private_input_closed=lambda: True,
            )
            resumed = await asyncio.to_thread(
                host.browser_command,
                app.id,
                {"op": "accessibility"},
                lease_token=lease.token,
                actor_agent_id=agent,
            )
            assert "Fixture account authenticated" in resumed["aria"]
            assert worker._private_transport_state == "read_only"
            assert await worker.page.evaluate("async () => (await fetch('/account')).ok") is True
            assert server.authenticated_reads == 2
            assert await worker.page.evaluate(
                "async () => {try {await fetch('/session',{method:'POST',body:'fixture-only'});"
                "return false;} catch {return true;}}"
            )
            assert server.posts == 1
            assert not artifacts.records  # raw private input never recorded
            assert server.password not in json.dumps(resumed) and server.session not in json.dumps(
                resumed
            )
            return {
                "profile": "potbot.private-signin-fixture/v1",
                "browser_version": worker.browser.version,
                "public_post_blocked": True,
                "fixture_post_accepted": server.accepted,
                "authenticated_account_reads": server.authenticated_reads,
                "private_view_closed_before_resume": True,
                "original_agent_resumed": True,
                "explicit_transport_activated_and_post_sealed": True,
                "post_after_resume_blocked": True,
                "raw_secret_absent_from_evidence": True,
                "production_xpra_verified": False,
                "production_auth_transport_verified": False,
                "native_passkey_verified": False,
                "live_account_verified": False,
            }
        finally:
            await worker.close()


def test_rendered_private_sign_in_journey():
    result = asyncio.run(rendered_journey())
    target = os.environ.get("POTBOT_PRIVATE_SIGNIN_RECEIPT")
    if target:
        Path(target).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
