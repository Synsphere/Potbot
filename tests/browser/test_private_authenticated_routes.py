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


def test_rendered_approved_cross_origin_popup_returns_shared_session():
    from playwright.async_api import Error, async_playwright

    rp = "https://fixture.example"
    idp = "https://accounts.google.com"
    seen = []
    scope = AuthenticatedHTTPSPolicy(
        rp, post_paths=(), max_posts=0, expires_unix=time.time() + 90, identity_provider="google-v1"
    )

    def fetch(url, method, *, policy, headers, body, **_):
        policy.target(url, method)
        seen.append((url, method))
        if url == rp + "/start":
            return RoutedResponse(
                200,
                {"content-type": "text/html"},
                b"<button onclick=\"window.open('https://accounts.google.com/o/oauth2/v2/auth?state=fixture')\">Sign in</button>",
            )
        if url == idp + "/o/oauth2/v2/auth?state=fixture":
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
                    "location": rp + "/callback?code=fixture",
                    "set-cookie": "provider=fixture; Domain=google.com; Secure; HttpOnly; Path=/",
                },
                b"",
            )
        if url == rp + "/callback?code=fixture":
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
                await popup.wait_for_url(rp + "/callback?code=fixture", timeout=8000)
                assert await popup.locator("h1").inner_text() == "Signed in"
                assert [method for _, method in seen].count("POST") == 1
                await page.goto(rp + "/account")
                assert await page.locator("h1").inner_text() == "Shared session"
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await popup.goto(idp + "/ManageAccount", timeout=3000)
                scope.seal_posts()
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await popup.goto(idp + "/o/oauth2/v2/auth", timeout=3000)
                await page.goto(rp + "/account")
                assert await page.locator("h1").inner_text() == "Shared session"
            finally:
                await browser.close()

    asyncio.run(exercise())
