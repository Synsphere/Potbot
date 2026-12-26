"""Authorization-gate credential discovery never reads arbitrary browser secrets."""

from __future__ import annotations

import json
import time
from uuid import uuid4

import pytest

from potbot.controller.browser_cogs import BrowserControlService
from potbot.controller.browser_login import (
    LoginGrant,
    LoginResolver,
    NativeKeystoreLogin,
    exact_origin,
)
from potbot.credentials import CredentialStore
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from tests.unit.test_browser_cogs_s37 import SESSION, Apps, Artifacts, policy, request

ORIGIN = "https://login.example.com"
TASK = "a" * 64


class Browser:
    """Trusted native-UI adapter contract, not a simulated model/password extraction."""

    def __init__(self, available=(), result="verified"):
        self.available = available
        self.result = result
        self.events = []

    def probe(self, source, grant):
        self.events.append(("probe", source, grant.session, grant.origin))
        return "available" if source in self.available else "absent"

    def attempt(self, source, grant):
        self.events.append(("attempt", source, grant.session, grant.origin))
        return self.result


class Keyring:
    def __init__(self):
        self.entries = {}
        self.reads = []

    def get_password(self, service, account):
        self.reads.append((service, account))
        return self.entries.get((service, account))

    def set_password(self, service, account, password):
        self.entries[(service, account)] = password

    def delete_password(self, service, account):
        del self.entries[(service, account)]


def grant(actor=None, sources=("native_keystore", "browser_vault", "passkey"), origin=ORIGIN):
    return LoginGrant(
        uuid4(),
        actor or WorkspaceContext(uuid4(), uuid4()),
        SESSION,
        origin,
        uuid4(),
        TASK,
        time.time() + 300,
        sources,
    )


def call(resolver, g, **kwargs):
    options = {
        "actor": g.actor,
        "session": g.session,
        "task_sha256": TASK,
        "current_url": lambda: ORIGIN + "/login?session=synthetic",
        "still_granted": lambda: True,
    }
    options.update(kwargs)
    return resolver.resolve("login", g, **options)


def test_passkey_first_and_no_password_lookup_after_verified():
    g = grant()
    browser = Browser(("passkey", "browser_vault"))
    vault = Keyring()
    result = call(
        LoginResolver(
            connected=browser, native=NativeKeystoreLogin(CredentialStore(backend=vault))
        ),
        g,
    )
    assert result.public() == {
        "status": "verified",
        "checks": [{"source": "passkey", "state": "available"}],
        "attempted_source": "passkey",
    }
    assert [e[:2] for e in browser.events] == [("probe", "passkey"), ("attempt", "passkey")]
    assert not vault.reads


def test_browser_native_password_manager_before_os_vault():
    g = grant()
    browser = Browser(("browser_vault",))
    vault = Keyring()
    result = call(
        LoginResolver(
            connected=browser, native=NativeKeystoreLogin(CredentialStore(backend=vault))
        ),
        g,
    )
    assert result.status == "verified" and result.attempted_source == "browser_vault"
    assert [e[:2] for e in browser.events] == [
        ("probe", "passkey"),
        ("probe", "browser_vault"),
        ("attempt", "browser_vault"),
    ]
    assert not vault.reads


def test_exact_account_keystore_check_and_no_secret_returned():
    g = grant()
    vault = Keyring()
    store = CredentialStore("fixture", backend=vault)
    store.set(g.vault_slot, "SYNTHETIC-PRIVATE-PASSWORD")
    vault.reads.clear()
    resolver = LoginResolver(connected=Browser(), native=NativeKeystoreLogin(store))
    public = call(resolver, g).public()
    assert public["status"] == "handoff" and public["attempted_source"] == "native_keystore"
    assert [r[1] for r in vault.reads] == ["fixture:" + g.vault_slot]
    assert "SYNTHETIC-PRIVATE-PASSWORD" not in json.dumps(public)
    assert grant(actor=g.actor, origin="https://other.example.com").vault_slot != g.vault_slot


@pytest.mark.parametrize(
    "response,status",
    [
        ("user_presence", "user_presence"),
        ("submitted", "verification_required"),
        ("rejected", "rejected"),
        ("unknown", "uncertain"),
        ("handoff", "handoff"),
    ],
)
def test_no_fallback_after_an_attempt(response, status):
    g = grant()
    browser = Browser(("passkey", "browser_vault"), response)
    result = call(LoginResolver(connected=browser, native=None), g)
    assert result.status == status
    assert len(browser.events) == 2


@pytest.mark.parametrize("gate", ["authorization", "consent", "mfa", "captcha", "unknown"])
def test_nonlogin_gates_never_touch_credential_sources(gate):
    g = grant()
    browser = Browser(("passkey",))
    resolver = LoginResolver(connected=browser, native=None)
    out = resolver.resolve(
        gate,
        g,
        actor=g.actor,
        session=g.session,
        task_sha256=TASK,
        current_url=lambda: (_ for _ in ()).throw(AssertionError("unexpected browser access")),
        still_granted=lambda: False,
    )
    assert out.status == "not_login" and not browser.events


@pytest.mark.parametrize(
    "url",
    [
        "http://login.example.com",
        "https://login.example.com.attacker.net",
        "https://login.example.com@attacker.net",
        "https://login.example.com:444",
        "https://other.example.com",
    ],
)
def test_wrong_origin_never_probes(url):
    browser = Browser(("passkey",))
    g = grant()
    with pytest.raises(ScopeDeniedError):
        call(LoginResolver(connected=browser, native=None), g, current_url=lambda: url)
    assert not browser.events


def test_grant_one_use_and_explicit_approved_sources():
    g = grant(sources=("browser_vault",))
    browser = Browser(("passkey", "browser_vault"))
    resolver = LoginResolver(connected=browser, native=None)
    assert call(resolver, g).attempted_source == "browser_vault"
    assert [e[:2] for e in browser.events] == [
        ("probe", "browser_vault"),
        ("attempt", "browser_vault"),
    ]
    with pytest.raises(ScopeDeniedError):
        call(resolver, g)
    assert exact_origin(ORIGIN + "/x?foo=bar", document=True) == ORIGIN


def test_scope_revocation_and_browser_origin_change_after_probe():
    g = grant()
    browser = Browser(("passkey",))
    origin = iter([ORIGIN, ORIGIN, "https://changed.example.com"])
    with pytest.raises(ScopeDeniedError):
        call(LoginResolver(connected=browser, native=None), g, current_url=lambda: next(origin))
    assert [e[:2] for e in browser.events] == [("probe", "passkey")]


def test_host_gate_blocks_ordinary_cog_until_independent_verification(monkeypatch):
    actor = WorkspaceContext(uuid4(), uuid4())
    g = grant(actor)
    apps, artifacts = Apps(actor), Artifacts()
    apps.result = {"url": ORIGIN + "/login"}
    browser = Browser(("passkey",), "user_presence")
    service = BrowserControlService(
        actor=actor,
        apps=apps,
        artifacts=artifacts,
        policy=policy(),
        approved_sessions=(SESSION,),
        login_resolver=LoginResolver(connected=browser, native=None),
    )
    active = [True]
    result = service.resolve_login_gate(
        "login", g, actor=actor, task_sha256=TASK, still_granted=lambda: active[0]
    )
    assert result.status == "user_presence" and not artifacts.records
    with pytest.raises(ScopeDeniedError):
        service.dispatch("observe", request({"op": "state"}), uuid4(), actor)
    with pytest.raises(ScopeDeniedError):
        service.reconcile_login(g, actor=actor, independently_verified=lambda: False)
    assert not artifacts.records
    from dataclasses import replace

    for forged in (replace(g, account=uuid4()), replace(g, task_sha256="b" * 64)):
        with pytest.raises(ScopeDeniedError):
            service.reconcile_login(forged, actor=actor, independently_verified=lambda: True)
    active[0] = False
    with pytest.raises(ScopeDeniedError):
        service.reconcile_login(g, actor=actor, independently_verified=lambda: True)
    active[0] = True

    def revoked_during_readback():
        active[0] = False
        return True

    with pytest.raises(ScopeDeniedError):
        service.reconcile_login(g, actor=actor, independently_verified=revoked_during_readback)
    active[0] = True
    with monkeypatch.context() as clock:
        clock.setattr("potbot.controller.browser_cogs.time.time", lambda: g.expires_unix)
        with pytest.raises(ScopeDeniedError):
            service.reconcile_login(g, actor=actor, independently_verified=lambda: True)
    with pytest.raises(ScopeDeniedError):
        service.dispatch("observe", request({"op": "state"}), uuid4(), actor)
    service.reconcile_login(g, actor=actor, independently_verified=lambda: True)
    assert (
        service.dispatch("observe", request({"op": "state"}), uuid4(), actor)["status"]
        == "recorded"
    )


def test_native_browser_bridge_checks_browser_vault_without_exposing_secret():
    from potbot.controller.browser_login import NativeCredentialManagerBridge

    requests = []

    def native_ui(body):
        requests.append(body)
        scope = {k: v for k, v in body.items() if k != "operation"}
        return {
            **scope,
            "status": "absent"
            if body["source"] == "passkey"
            else ("available" if body["operation"] == "probe" else "user_presence"),
        }

    g = grant()
    result = call(LoginResolver(connected=NativeCredentialManagerBridge(native_ui), native=None), g)
    assert result.status == "user_presence" and result.attempted_source == "browser_vault"
    assert [(x["operation"], x["source"]) for x in requests] == [
        ("probe", "passkey"),
        ("probe", "browser_vault"),
        ("sign_in", "browser_vault"),
    ]
    assert all(x["origin"] == ORIGIN and x["session"] == SESSION for x in requests)


def test_native_browser_bridge_fails_closed_on_secret_or_wrong_session():
    from potbot.controller.browser_login import NativeCredentialManagerBridge

    def bad_reply(body):
        value = {k: v for k, v in body.items() if k != "operation"}
        return {**value, "status": "available", "password": "not allowed"}

    out = call(
        LoginResolver(connected=NativeCredentialManagerBridge(bad_reply), native=None), grant()
    )
    assert out.status == "uncertain" and "password" not in json.dumps(out.public())


def test_private_passkey_commands_are_not_public_or_cog_operations():
    from potbot.domain.errors import InvalidInputError
    from potbot.tools.browser_cog_contracts import validate_request
    from potbot.tools.xpra_browser_worker import browser_operation_may_mutate, validate_command

    for op in ("auth.passkey.probe", "auth.passkey.begin"):
        command = {"op": op, "origin": ORIGIN}
        with pytest.raises(ValueError):
            validate_command(command)
        with pytest.raises((InvalidInputError, ScopeDeniedError)):
            validate_request("act", request(command))
        assert validate_command(command, allow_login=True) == command
        assert browser_operation_may_mutate(command) is (op == "auth.passkey.begin")
        with pytest.raises(ValueError):
            validate_command({**command, "origin": ORIGIN + "/login"}, allow_login=True)


def test_concrete_passkey_adapter_uses_private_host_commands_and_pauses():
    from potbot.controller.browser_login import ControlledBrowserPasskey

    calls = []

    def command(g, action):
        calls.append(action)
        return {"status": "available" if action["op"].endswith("probe") else "user_presence"}

    g = grant()
    out = call(LoginResolver(connected=ControlledBrowserPasskey(command), native=None), g)
    assert out.status == "user_presence" and out.attempted_source == "passkey"
    assert calls == [
        {"op": "auth.passkey.probe", "origin": ORIGIN},
        {"op": "auth.passkey.begin", "origin": ORIGIN},
    ]


def test_website_credential_cli_never_accepts_or_returns_plaintext(monkeypatch, capsys):
    import potbot.credentials as credentials
    from potbot.controller.browser_login import login_vault_slot

    g = grant()
    backend = Keyring()
    store = CredentialStore("fixture", backend=backend)
    monkeypatch.setattr(credentials, "native_backend", lambda: backend)
    monkeypatch.setattr(credentials, "_hidden_prompt", lambda _: "SYNTHETIC-PASSWORD")
    args = [
        "--profile",
        "fixture",
        "--workspace",
        str(g.actor.workspace_id),
        "--principal",
        str(g.actor.principal_id),
        "--origin",
        g.origin,
        "--account",
        str(g.account),
    ]

    def run(command):
        return credentials.main(args[:2] + [command] + args[2:])

    assert run("browser-login-set") == 0
    assert store.get(login_vault_slot(g.actor, g.origin, g.account)) == "SYNTHETIC-PASSWORD"
    assert run("browser-login-status") == 0
    assert run("browser-login-delete") == 0
    assert store.get(g.vault_slot) is None
    assert "SYNTHETIC-PASSWORD" not in capsys.readouterr().out
