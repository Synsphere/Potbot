"""Synthetic Google identity-provider scope; no real external account or network."""

from __future__ import annotations

import time
from uuid import uuid4

import pytest

from potbot.api.native_approvals import parse_private
from potbot.controller.browser_login import AuthenticatedTransportGrant
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import (
    sign_private_signin_preparation,
    verify_private_signin_preparation,
)
from potbot.tools.browser_https_routes import (
    GOOGLE_PROVIDER_HOSTS,
    GOOGLE_PROVIDER_POST_BUDGET,
    AuthenticatedHTTPSPolicy,
    EgressDenied,
    _private_request_headers,
)
from potbot.tools.connect_policy import ConnectPolicy
from potbot.tools.private_signin_approvals import PrivateSignInInbox

RP = "https://fixture.example"
IDP = "https://accounts.google.com"
LOGIN = IDP + "/signin/fixture"
PROFILE = "google-v1"


def scope(**kw):
    return AuthenticatedHTTPSPolicy(
        RP, post_paths=("/login",), max_posts=1, expires_unix=time.time() + 90, **kw
    )


def test_provider_scope_and_independent_budgets():
    p = scope(identity_provider=PROFILE)
    assert p.target(IDP + "/o/oauth2/v2/auth?state=fixture", "GET")
    assert p.target("https://www.gstatic.com/recaptcha/fixture.js", "GET")
    assert p.target("https://www.google.com/recaptcha/api2/fixture", "POST")
    for url, method in [
        (IDP + "/ManageAccount", "GET"),
        (IDP + "/signin/%2e%2e/ManageAccount", "GET"),
        ("https://google.example/signin/fixture", "GET"),
        ("https://www.gstatic.com/recaptcha/fixture.js", "POST"),
        ("https://www.google.com/search", "GET"),
        (RP + "/other", "POST"),
    ]:
        with pytest.raises(EgressDenied):
            p.target(url, method)
    assert p.redirect(LOGIN, RP + "/account") == RP + "/account"
    for _ in range(GOOGLE_PROVIDER_POST_BUDGET):
        p.consume_post(LOGIN)
    with pytest.raises(EgressDenied):
        p.consume_post(LOGIN)
    p.consume_post(RP + "/login")
    with pytest.raises(EgressDenied):
        p.consume_post(RP + "/login")
    p.seal_posts()
    assert p.target(RP + "/account", "GET")
    for url in (LOGIN, "https://www.gstatic.com/recaptcha/test.js"):
        with pytest.raises(EgressDenied):
            p.target(url, "GET")
    with pytest.raises(EgressDenied):
        scope().target(LOGIN, "GET")
    with pytest.raises(EgressDenied):
        scope(identity_provider="arbitrary")


def test_origin_cookie_isolation():
    p = scope(identity_provider=PROFILE)
    headers = {
        "origin": IDP,
        "referer": LOGIN + "?state=SECRET",
        "content-type": "application/x-www-form-urlencoded",
        "cookie": "fixture=a",
    }
    got = _private_request_headers(p, "POST", headers, b"fixture=1", url=LOGIN)
    assert got["origin"] == IDP and got["referer"] == IDP + "/"
    assert p.cookie_domain_allowed("accounts.google.com", "google.com")
    assert not p.cookie_domain_allowed("fixture.example", "google.com")
    assert "cookie" not in _private_request_headers(
        p, "GET", {"cookie": "fixture=a"}, b"", url="https://www.gstatic.com/recaptcha/fixture.js"
    )
    with pytest.raises(EgressDenied):
        _private_request_headers(
            p, "POST", {**headers, "origin": "https://foreign.example"}, b"x", url=LOGIN
        )
    with pytest.raises(EgressDenied):
        _private_request_headers(p, "POST", {**headers, "origin": RP}, b"x", url=LOGIN)


def test_scope_review_and_proof_are_bound():
    actor = WorkspaceContext(uuid4(), uuid4())
    inbox = PrivateSignInInbox(actor.workspace_id, actor.principal_id)
    calls = []
    row = inbox.request(
        actor=actor,
        agent=uuid4(),
        session="a" * 32,
        origin=RP,
        account=uuid4(),
        task_sha="b" * 64,
        post_paths=("/login",),
        max_posts=1,
        read_after=True,
        identity_provider=PROFILE,
        activate=lambda *args: calls.append(args),
        cancel=lambda: None,
    )
    assert row["identityProvider"] == PROFILE and not calls
    inbox.decide(row["id"], 0, "signin_approve")
    grant = calls[0][1]
    assert isinstance(grant, AuthenticatedTransportGrant) and grant.identity_provider == PROFILE
    assert parse_private(row).identity_provider == PROFILE
    command = {
        "confirm": True,
        "requestId": str(uuid4()),
        "agentId": str(uuid4()),
        "accountId": str(uuid4()),
        "url": RP + "/login",
        "task": "fixture",
        "postPaths": ["/login"],
        "maxPosts": 1,
        "readAfterSignIn": True,
        "identityProvider": PROFILE,
    }
    proof = sign_private_signin_preparation("a" * 44, actor.workspace_id, command, 100)
    verify_private_signin_preparation("a" * 44, actor.workspace_id, command, 100, proof, now=100)
    with pytest.raises(ScopeDeniedError):
        verify_private_signin_preparation(
            "a" * 44,
            actor.workspace_id,
            {k: v for k, v in command.items() if k != "identityProvider"},
            100,
            proof,
            now=100,
        )


def test_linux_broker_scope_shrinks():
    import socketserver

    if not hasattr(socketserver, "UnixStreamServer"):
        pytest.skip("Unix-only broker")
    from potbot.tools.approved_browser_gateway import ApprovedBrowserGateway

    # Pure policy test, no Unix socket or host connection on Windows.
    gateway = object.__new__(ApprovedBrowserGateway)
    gateway._primary_host = "fixture.example"
    gateway.policy = ConnectPolicy(("fixture.example",))
    gateway.deadline = time.monotonic() + 300
    assert gateway.policy.hosts == ("fixture.example",)
    gateway.admit_identity_provider(PROFILE, time.time() + 90)
    assert set(gateway.policy.hosts) == {"fixture.example", *GOOGLE_PROVIDER_HOSTS}
    gateway.seal_identity_provider()
    assert gateway.policy.hosts == ("fixture.example",)
