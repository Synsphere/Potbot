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
                scope.revoke()
                with pytest.raises(Error, match="ERR_BLOCKED_BY_CLIENT"):
                    await page.goto(origin + "/account", timeout=3000)
            finally:
                await browser.close()

    asyncio.run(exercise())
