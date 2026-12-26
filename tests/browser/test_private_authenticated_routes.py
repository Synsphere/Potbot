"""Real Chromium consumes scoped multi-cookie redirect without a POST replay."""

import asyncio
import os
import time
from urllib.parse import parse_qs

import pytest

from potbot.tools.browser_https_routes import (
    AuthenticatedHTTPSPolicy,
    RoutedResponse,
    install_authenticated_https_routes,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("POTBOT_RUN_PRIVATE_SIGNIN_JOURNEY") != "1",
    reason="explicit rendered private HTTPS fixture not requested",
)


def test_rendered_private_redirect_preserves_cookies_and_never_replays_form():
    from playwright.async_api import Error, async_playwright

    origin = "https://fixture.example"
    seen = []
    scope = AuthenticatedHTTPSPolicy(
        origin,
        post_paths=("/login",),
        expires_unix=time.time() + 90,
        max_posts=1,
    )

    def fetch(url, method, *, policy, headers, body, **_):
        policy.target(url, method)
        seen.append((url, method))
        if url == origin + "/login" and method == "GET":
            return RoutedResponse(
                200,
                {"content-type": "text/html"},
                b"<form method=post><input name=a value=b><button>Sign in</button></form>",
            )
        if url == origin + "/login" and method == "POST":
            policy.consume_post()
            assert parse_qs(body.decode()) == {"a": ["b"]}
            assert headers["origin"] == origin
            return RoutedResponse(
                303,
                {
                    "location": "/account",
                    "set-cookie": "fixture_a=one; Secure; HttpOnly; Path=/\nfixture_b=two; Secure; HttpOnly; Path=/",
                },
                b"",
            )
        if url == origin + "/account" and method == "GET":
            assert set(headers.get("cookie", "").split("; ")) == {"fixture_a=one", "fixture_b=two"}
            return RoutedResponse(
                200, {"content-type": "text/html"}, b"<h1>Authenticated fixture</h1>"
            )
        raise AssertionError("unapproved fixture request")

    async def exercise():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True, args=["--disable-gpu", "--disable-background-networking"]
            )
            try:
                ctx = await browser.new_context(service_workers="block")
                await install_authenticated_https_routes(
                    ctx, "fixture-socket", "fixture-token", policy=scope, fetch=fetch
                )
                page = await ctx.new_page()
                await page.goto(origin + "/login")
                await page.locator("button").click(no_wait_after=True)
                await page.wait_for_url(origin + "/account", timeout=8000)
                assert await page.locator("h1").inner_text() == "Authenticated fixture"
                assert [method for _, method in seen].count("POST") == 1
                assert all(url.startswith(origin + "/") for url, _ in seen)
                assert len(await ctx.cookies()) == 2
                # A real secondary popup in the same sandbox context sees
                # both authenticated HttpOnly cookies without copying them.
                before_popup = len(seen)
                async with page.expect_popup() as pending:
                    await page.evaluate("(url) => window.open(url, '_blank')", origin + "/account")
                popup = await pending.value
                await popup.wait_for_load_state("domcontentloaded")
                assert await popup.locator("h1").inner_text(timeout=8000) == "Authenticated fixture"
                assert popup.context is ctx
                assert seen[before_popup:] == [(origin + "/account", "GET")]
                # An iframe must still never reach the authenticated fetch.
                before_frame = len(seen)
                await page.evaluate(
                    """(url) => new Promise(resolve => {
                    const frame = document.createElement('iframe');
                    frame.onload = resolve;
                    frame.src = url;
                    document.body.appendChild(frame);
                })""",
                    origin + "/account",
                )
                assert len(seen) == before_frame
                another = await ctx.new_page()
                await another.goto(origin + "/account")
                assert await another.locator("h1").inner_text() == "Authenticated fixture"
                foreign = await browser.new_context(service_workers="block")
                try:
                    assert await foreign.cookies(origin) == []
                finally:
                    await foreign.close()
                assert [method for _, method in seen].count("POST") == 1
                scope.seal_posts()
                await popup.goto(origin + "/account")
                assert await popup.evaluate(
                    """async (url) => {
                    try { await fetch(url, {method: 'POST', body: 'a=b'}); return false; }
                    catch { return true; }
                }""",
                    origin + "/login",
                )
                assert [method for _, method in seen].count("POST") == 1
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await popup.goto("https://foreign.example/account", timeout=3000)
                scope.revoke()
                for view in (page, popup, another):
                    with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                        await view.goto(origin + "/account", timeout=3000)
            finally:
                await browser.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("distrokid", [False, True])
def test_rendered_approved_cross_origin_popup_returns_shared_session(distrokid):
    from playwright.async_api import Error, async_playwright

    rp = "https://distrokid.com" if distrokid else "https://fixture.example"
    idp = "https://accounts.google.com"
    auth = "https://auth.distrokid.com"
    idp_start = idp + "/o/oauth2/v2/auth?state=fixture"
    auth_start = (
        auth + "/oauth2/authorize?identity_provider=Google&"
        "redirect_uri=https%3A%2F%2Fdistrokid.com%2Fsignin%2Fsocial&state=fixture"
    )
    auth_callback = auth + "/oauth2/idpresponse?code=fixture"
    final_callback = rp + ("/signin/social?code=fixture" if distrokid else "/callback?code=fixture")
    seen = []
    scope = AuthenticatedHTTPSPolicy(
        rp,
        post_paths=(),
        max_posts=0,
        expires_unix=time.time() + 90,
        identity_provider="distrokid-google-v1" if distrokid else "google-v1",
    )

    def fetch(url, method, *, policy, headers, body, **_):
        policy.target(url, method)
        seen.append((url, method))
        if url == rp + "/start":
            return RoutedResponse(
                200,
                {"content-type": "text/html"},
                f"<button onclick=\"window.open('{auth_start if distrokid else idp_start}')\">Sign in</button>".encode(),
            )
        if distrokid and url == auth_start:
            return RoutedResponse(302, {"location": idp_start}, b"")
        if url == idp_start:
            return RoutedResponse(
                200,
                {"content-type": "text/html"},
                b'<form method="post" action="/signin/fixture"><input name="fixture" value="yes"><button>Continue</button></form>',
            )
        if url == idp + "/signin/fixture" and method == "POST":
            assert headers["origin"] == idp and parse_qs(body.decode()) == {"fixture": ["yes"]}
            policy.consume_post(url)
            return RoutedResponse(
                303,
                {
                    "location": auth_callback if distrokid else final_callback,
                    "set-cookie": "provider=fixture; Domain=google.com; Secure; HttpOnly; Path=/",
                },
                b"",
            )
        if distrokid and url == auth_callback:
            assert "provider=" not in headers.get("cookie", "")
            return RoutedResponse(302, {"location": final_callback}, b"")
        if url == final_callback:
            assert "provider=" not in headers.get("cookie", "")
            return RoutedResponse(
                200,
                {
                    "content-type": "text/html",
                    "set-cookie": "session=fixture; Secure; HttpOnly; Path=/",
                },
                b"<h1>Signed in</h1>",
            )
        if url == rp + "/account":
            assert headers.get("cookie") == "session=fixture"
            return RoutedResponse(200, {"content-type": "text/html"}, b"<h1>Shared session</h1>")
        raise AssertionError("unexpected synthetic request")

    async def exercise():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True, args=["--disable-gpu", "--disable-background-networking"]
            )
            try:
                ctx = await browser.new_context(service_workers="block")
                await install_authenticated_https_routes(
                    ctx, "fixture-socket", "fixture-token", policy=scope, fetch=fetch
                )
                page = await ctx.new_page()
                await page.goto(rp + "/start")
                async with page.expect_popup() as pending:
                    await page.locator("button").click()
                popup = await pending.value
                await popup.locator("button").click(timeout=8000, no_wait_after=True)
                await popup.wait_for_url(final_callback, timeout=8000)
                if distrokid:
                    assert (auth_start, "GET") in seen and (auth_callback, "GET") in seen
                assert await popup.locator("h1").inner_text() == "Signed in"
                assert [method for _, method in seen].count("POST") == 1
                await page.goto(rp + "/account")
                assert await page.locator("h1").inner_text() == "Shared session"
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await popup.goto(idp + "/ManageAccount", timeout=3000)
                if distrokid:
                    with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                        await popup.goto(auth + "/oauth2/token", timeout=3000)
                scope.seal_posts()
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await popup.goto(idp + "/o/oauth2/v2/auth", timeout=3000)
                await page.goto(rp + "/account")
                assert await page.locator("h1").inner_text() == "Shared session"
            finally:
                await browser.close()

    asyncio.run(exercise())


def test_signin_preparation_commits_before_slow_script_finishes():
    import threading

    from playwright.async_api import async_playwright

    from potbot.tools.browser_https_routes import RoutedNavigation, install_https_routes
    from potbot.tools.xpra_browser_worker import BrowserWorker

    rp = "https://fixture.example"
    started = threading.Event()
    release = threading.Event()
    calls = []

    def fetch(url, method, **_):
        calls.append((url, method))
        if url == rp + "/start":
            return RoutedResponse(302, {"location": "/login"}, b"")
        if url == rp + "/login":
            return RoutedResponse(
                200,
                {"content-type": "text/html"},
                b'<script src="/slow.js"></script><h1>Sign in</h1>',
            )
        if url == rp + "/slow.js":
            started.set()
            assert release.wait(12), "fixture was not released"
            return RoutedResponse(200, {"content-type": "application/javascript"}, b"")
        raise AssertionError("unexpected synthetic request")

    async def exercise():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=["--disable-gpu"])
            try:
                context = await browser.new_context(service_workers="block")
                navigation = RoutedNavigation()
                await install_https_routes(
                    context,
                    "fixture-socket",
                    "fixture-token",
                    fetch=fetch,
                    navigation=navigation,
                )
                page = await context.new_page()
                worker = BrowserWorker("playwright", False)
                worker.page = page
                worker._navigation = navigation
                data = {"op": "navigate", "url": rp + "/start", "completion": "commit"}
                with pytest.raises(ValueError):
                    await worker.execute(data)
                result = await asyncio.wait_for(worker.execute(data, allow_login=True), timeout=5)
                assert result == {
                    "url": rp + "/login",
                    "status": 200,
                    "navigationCommitted": True,
                }
                assert not release.is_set()
                assert await asyncio.to_thread(started.wait, 5)
                release.set()
                assert await page.locator("h1").inner_text() == "Sign in"
                assert calls.count((rp + "/start", "GET")) == 1
                assert calls.count((rp + "/login", "GET")) == 1
            finally:
                release.set()
                await browser.close()

    asyncio.run(exercise())


def test_combined_csp_enforces_both_independent_policies_in_real_chromium():
    from playwright.async_api import async_playwright

    from potbot.tools.browser_https_routes import _preserve_csp

    rp = "https://fixture.example"
    scope = AuthenticatedHTTPSPolicy(
        rp,
        post_paths=(),
        max_posts=0,
        expires_unix=time.time() + 90,
    )
    headers = {"content-type": "text/html"}
    _preserve_csp(
        headers, "script-src 'unsafe-inline'; img-src 'none'", field_limit=4096, total_limit=16384
    )
    _preserve_csp(headers, "script-src 'none'; img-src 'self'", field_limit=4096, total_limit=16384)
    seen = []

    def fetch(url, method, **_):
        seen.append((url, method))
        assert url == rp + "/"
        return RoutedResponse(
            200,
            headers,
            b"<script>window.policyFailed=true</script><h1>Fixture</h1>"
            b'<img id="image" src="/forbidden.png">',
        )

    async def exercise():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                ctx = await browser.new_context(service_workers="block")
                await install_authenticated_https_routes(
                    ctx, "fixture-socket", "fixture-token", policy=scope, fetch=fetch
                )
                page = await ctx.new_page()
                await page.goto(rp + "/")
                assert await page.locator("h1").inner_text() == "Fixture"
                assert await page.evaluate("window.policyFailed === undefined")
                assert await page.locator("#image").evaluate(
                    "(el) => el.complete && el.naturalWidth === 0"
                )
                assert seen == [(rp + "/", "GET")]
            finally:
                await browser.close()

    asyncio.run(exercise())
