"""S8: operator-only provider credential setup, with no secret disclosure."""

from __future__ import annotations

import json
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from potbot.api.ui_api_setup import register_api_setup_routes
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, DomainError, ScopeDeniedError

SETUP = "private-setup-" + "q" * 48
WORKSPACE_TOKEN = "workspace-access-" + "w" * 48
ORIGIN = "http://localhost:3100"


class MemoryNativeVault:
    profile = "operator-fixture"

    def __init__(self):
        self.items = {"api.setup_token": SETUP}
        self.locked = False

    def get(self, name):
        if self.locked:
            raise CapabilityUnavailableError("unavailable")
        return self.items.get(name)

    def set(self, name, value):
        if self.locked:
            raise CapabilityUnavailableError("unavailable")
        self.items[name] = value
        assert self.items[name] == value

    def delete(self, name):
        if self.locked:
            raise CapabilityUnavailableError("unavailable")
        return self.items.pop(name, None) is not None


class Credentials:
    def __init__(self):
        self.environment = {}
        self.store = MemoryNativeVault()

    def resolve(self, reference):
        name = reference.removeprefix("secret://providers/")
        from potbot.service_credentials import provider_credential_variable

        return self.environment.get(provider_credential_variable(name)) or self.store.get(
            "providers." + name
        )


def setup_app(allowed_origins=(ORIGIN,)):
    credentials = Credentials()
    database_calls = []
    identity = WorkspaceContext(uuid4(), uuid4())

    class Database:
        @contextmanager
        def transaction(self, context):
            database_calls.append(context)
            assert context == identity
            yield None

    def authenticate(value):
        if value != "Bearer " + WORKSPACE_TOKEN:
            raise ScopeDeniedError("Workspace access denied")
        return identity

    app = FastAPI()

    @app.exception_handler(DomainError)
    async def domain_errors(_request, error):
        return JSONResponse({"error": error.code.value}, status_code=403)

    service = register_api_setup_routes(app, Database(), authenticate, allowed_origins, credentials)
    return TestClient(app), service, credentials, database_calls


def headers(*, admin=True, origin=True, workspace=True):
    value = {"authorization": "Bearer " + (WORKSPACE_TOKEN if workspace else "invalid-token")}
    if admin:
        value["x-potbot-setup-token"] = SETUP
    if origin:
        value["origin"] = ORIGIN
    return value


def test_setup_catalog_is_status_only_and_matches_installed_provider_routes():
    from flowproviders import list_providers

    client, _service, credentials, calls = setup_app()
    credentials.store.set("providers.openai", "vault-secret-123")
    res = client.get("/v1/ui/setup/apis", headers=headers())
    assert res.status_code == 200
    data = res.json()
    assert data["schema"] == "potbot-api-setup/v1"
    assert data["secretsExposed"] is False
    assert {p["id"] for p in data["providers"]} == {p.id for p in list_providers()}
    openai = next(p for p in data["providers"] if p["id"] == "openai")
    assert openai["configured"] and openai["source"] == "native_vault"
    assert "vault-secret-123" not in res.text and SETUP not in res.text
    assert calls


def test_user_workspace_bearer_does_not_grant_vault_read_write_or_delete():
    client, _service, credentials, _ = setup_app()
    for method, path, body in [
        ("get", "/v1/ui/setup/apis", None),
        (
            "put",
            "/v1/ui/setup/apis/openai",
            {"key": "secret-123", "confirm": True, "replace": False},
        ),
        ("delete", "/v1/ui/setup/apis/openai", {"confirm": True}),
    ]:
        res = client.request(
            method.upper(), path, headers=headers(admin=False), **({"json": body} if body else {})
        )
        assert res.status_code >= 400
    assert credentials.store.get("providers.openai") is None
    assert client.get("/v1/ui/setup/apis", headers=headers(workspace=False)).status_code >= 400
    assert (
        client.get(
            "/v1/ui/setup/apis", headers={**headers(), "x-potbot-setup-token": "wrong"}
        ).status_code
        >= 400
    )


def test_managed_workbench_origins_admit_inventory_and_save_but_still_require_setup(tmp_path):
    from flowproviders import list_providers

    from potbot.service import ServiceConfig, _api_allowed_origins

    config = ServiceConfig(
        str(uuid4()), str(uuid4()), str(tmp_path / "providers.json"), frontend_enabled=True
    )
    client, _, credentials, _ = setup_app(_api_allowed_origins(config))
    endpoint = "/v1/ui/setup/apis"
    payload = {"key": "fixture-key", "confirm": True, "replace": False}
    for origin in ("http://localhost:3100", "http://127.0.0.1:3100"):
        inventory = client.get(endpoint, headers={**headers(), "origin": origin})
        assert inventory.status_code == 200
        assert len(inventory.json()["providers"]) == len(list_providers())
        assert (
            client.put(
                endpoint + "/openai",
                headers={**headers(admin=False), "origin": origin},
                json=payload,
            ).status_code
            == 403
        )
    for origin in ("http://localhost:3101", "https://foreign.example"):
        assert (
            client.put(
                endpoint + "/openai", headers={**headers(), "origin": origin}, json=payload
            ).status_code
            == 403
        )
    assert credentials.store.get("providers.openai") is None
    saved = client.put(
        endpoint + "/openai", headers={**headers(), "origin": "http://127.0.0.1:3100"}, json=payload
    )
    assert saved.status_code == 200 and saved.json()["configured"] is True
    assert "fixture-key" not in saved.text


def test_exact_provider_allowlist_and_no_query_credentials():
    client, _service, _, _ = setup_app()
    assert client.get("/v1/ui/setup/apis?key=sensitive", headers=headers()).status_code >= 400
    res = client.put(
        "/v1/ui/setup/apis/unknown",
        headers=headers(),
        json={"key": "value", "confirm": True, "replace": False},
    )
    assert res.status_code >= 400
    assert "value" not in res.text


def test_provider_create_rotate_and_delete_never_return_key():
    client, _, credentials, _ = setup_app()
    create = client.put(
        "/v1/ui/setup/apis/gemini",
        headers=headers(),
        json={"key": "new-key", "confirm": True, "replace": False},
    )
    assert create.status_code == 200 and create.json()["configured"]
    assert credentials.store.get("providers.gemini") == "new-key"
    assert "new-key" not in create.text
    conflict = client.put(
        "/v1/ui/setup/apis/gemini",
        headers=headers(),
        json={"key": "newest-key", "confirm": True, "replace": False},
    )
    assert conflict.status_code >= 400
    rotated = client.put(
        "/v1/ui/setup/apis/gemini",
        headers=headers(),
        json={"key": "newest-key", "confirm": True, "replace": True},
    )
    assert rotated.status_code == 200 and credentials.store.get("providers.gemini") == "newest-key"
    removed = client.request(
        "DELETE", "/v1/ui/setup/apis/gemini", headers=headers(), json={"confirm": True}
    )
    assert removed.status_code == 200 and removed.json()["deleted"]
    assert credentials.store.get("providers.gemini") is None


@pytest.mark.parametrize("value", ["", "contains space", "line\nbreak", "\x00", "ä", "x" * 4097])
def test_invalid_key_rejected_without_save(value):
    client, _, credentials, _ = setup_app()
    res = client.put(
        "/v1/ui/setup/apis/openai",
        headers=headers(),
        json={"key": value, "confirm": True, "replace": False},
    )
    assert res.status_code >= 400
    assert credentials.store.get("providers.openai") is None
    assert value not in res.text if value else True


def test_environment_override_prevents_ineffective_edits():
    client, _, credentials, _ = setup_app()
    credentials.environment["OPENAI_API_KEY"] = "env-overrides-native"
    status = client.get("/v1/ui/setup/apis", headers=headers()).json()
    obj = next(p for p in status["providers"] if p["id"] == "openai")
    assert obj["source"] == "environment" and not obj["editable"]
    assert (
        client.put(
            "/v1/ui/setup/apis/openai",
            headers=headers(),
            json={"key": "new-key", "confirm": True, "replace": True},
        ).status_code
        >= 400
    )
    assert (
        client.request(
            "DELETE", "/v1/ui/setup/apis/openai", headers=headers(), json={"confirm": True}
        ).status_code
        >= 400
    )
    assert credentials.store.get("providers.openai") is None


def test_origin_rejected_and_duplicate_json_key_rejected():
    client, _, credentials, _ = setup_app()
    assert (
        client.put(
            "/v1/ui/setup/apis/xai",
            headers=headers(origin=False),
            json={"key": "new-key", "confirm": True, "replace": False},
        ).status_code
        >= 400
    )
    assert (
        client.put(
            "/v1/ui/setup/apis/xai",
            headers={**headers(), "origin": "https://evil.example"},
            json={"key": "new-key", "confirm": True, "replace": False},
        ).status_code
        >= 400
    )
    raw = b'{"key":"first","key":"second","confirm":true,"replace":false}'
    res = client.put(
        "/v1/ui/setup/apis/xai",
        headers={**headers(), "content-type": "application/json"},
        content=raw,
    )
    assert res.status_code >= 400 and credentials.store.get("providers.xai") is None


def test_locked_vault_is_safe_and_setup_unavailable():
    client, _, creds, _ = setup_app()
    creds.store.locked = True
    res = client.get("/v1/ui/setup/apis", headers=headers())
    assert res.status_code >= 400
    assert SETUP not in res.text


def test_metadata_probe_only_when_confirmed_and_never_returns_response_secrets():
    client, service, credentials, _ = setup_app()
    credentials.store.set("providers.anthropic", "secret-probe")
    calls = []

    def probe(_creds, provider):
        calls.append(provider)
        return 13

    service.probe = probe
    res = client.post("/v1/ui/setup/apis/anthropic/test", headers=headers(), json={"confirm": True})
    assert res.status_code == 200 and res.json()["modelCount"] == 13
    assert calls == ["anthropic"]
    assert (
        client.post(
            "/v1/ui/setup/apis/anthropic/test", headers=headers(), json={"confirm": False}
        ).status_code
        >= 400
    )
    assert "secret-probe" not in res.text


def test_put_payload_size_is_bounded_with_no_partial_write():
    client, _, credentials, _ = setup_app()
    res = client.put(
        "/v1/ui/setup/apis/openai",
        headers=headers(),
        json={"key": "a" * 7000, "confirm": True, "replace": False},
    )
    assert res.status_code >= 400
    assert credentials.store.get("providers.openai") is None


@pytest.mark.parametrize("provider", ["groq", "recraft-mcp"])
def test_new_route_values_save_native_credentials_without_exposing_or_probing_them(provider):
    from potbot.service_credentials import provider_credential_variable

    client, service, credentials, calls = setup_app()
    service.probe = lambda *_: pytest.fail("Saving a credential must not contact its provider")
    secret = "dynamic-route-credential-canary"
    saved = client.put(
        "/v1/ui/setup/apis/" + provider,
        headers=headers(),
        json={"values": {"api_key": secret}, "confirm": True, "replace": False},
    )
    assert saved.status_code == 200
    state = saved.json()
    assert state["id"] == provider and state["configured"] and state["credentialConfigured"]
    assert state["source"] == "native_vault"
    assert state["environmentVariable"] == provider_credential_variable(provider)
    assert not state["reasoningSupported"]
    if provider.endswith("-mcp"):
        assert state["credentialLabel"] == "OAuth access token"
        assert not state["modelDiscoverySupported"]
    assert credentials.store.get("providers." + provider) == secret
    inventory = client.get("/v1/ui/setup/apis", headers=headers())
    assert inventory.status_code == 200
    assert secret not in saved.text and secret not in inventory.text
    assert SETUP not in saved.text and SETUP not in inventory.text
    assert saved.headers["cache-control"] == "private, no-store"
    assert calls


def test_cloudflare_http_configuration_persists_and_option_only_edit_preserves_token():
    client, _, credentials, _ = setup_app()
    endpoint = "/v1/ui/setup/apis/cloudflare"
    secret = "cloudflare-credential-canary"
    saved = client.put(
        endpoint,
        headers=headers(),
        json={
            "values": {"api_key": secret, "account_id": "account_first"},
            "confirm": True,
            "replace": False,
        },
    )
    assert saved.status_code == 200 and saved.json()["configured"]
    assert saved.json()["configuration"] == {"account_id": "account_first"}
    updated = client.put(
        endpoint,
        headers=headers(),
        json={"values": {"account_id": "account_second"}, "confirm": True, "replace": False},
    )
    assert updated.status_code == 200 and updated.json()["configured"]
    assert updated.json()["configuration"] == {"account_id": "account_second"}
    assert credentials.store.get("providers.cloudflare") == secret
    assert json.loads(credentials.store.get("provider_options.cloudflare")) == {
        "account_id": "account_second"
    }
    assert secret not in saved.text and secret not in updated.text
    assert secret not in credentials.store.get("provider_options.cloudflare")


def test_http_environment_token_allows_options_and_blocks_combined_credential_replacement():
    client, _, credentials, _ = setup_app()
    endpoint = "/v1/ui/setup/apis/cloudflare"
    secret = "environment-token-credential-canary"
    credentials.environment["CLOUDFLARE_API_TOKEN"] = secret
    state = next(
        provider
        for provider in client.get("/v1/ui/setup/apis", headers=headers()).json()["providers"]
        if provider["id"] == "cloudflare"
    )
    assert state["status"] == "configuration_required"
    assert state["configurationEditable"] and not state["credentialEditable"]
    options = client.put(
        endpoint,
        headers=headers(),
        json={"values": {"account_id": "account_kept"}, "confirm": True, "replace": False},
    )
    assert options.status_code == 200 and options.json()["configured"]
    assert options.json()["source"] == "environment"
    rejected = client.put(
        endpoint,
        headers=headers(),
        json={
            "values": {"api_key": "replacement-token-canary", "account_id": "account_changed"},
            "confirm": True,
            "replace": True,
        },
    )
    assert rejected.status_code == 403
    assert credentials.store.get("providers.cloudflare") is None
    assert json.loads(credentials.store.get("provider_options.cloudflare")) == {
        "account_id": "account_kept"
    }
    assert credentials.environment["CLOUDFLARE_API_TOKEN"] == secret
    assert secret not in options.text and secret not in rejected.text
    assert "replacement-token-canary" not in rejected.text


@pytest.mark.parametrize(
    "request_headers",
    [
        headers(admin=False),
        headers(workspace=False),
        headers(origin=False),
        {**headers(), "origin": "https://foreign.example"},
        {**headers(), "sec-fetch-site": "cross-site"},
    ],
)
def test_values_configuration_requires_workspace_setup_and_same_origin_before_writes(
    request_headers,
):
    client, _, credentials, _ = setup_app()
    rejected = client.put(
        "/v1/ui/setup/apis/cloudflare",
        headers=request_headers,
        json={
            "values": {"api_key": "rejected-credential-canary", "account_id": "account_rejected"},
            "confirm": True,
            "replace": False,
        },
    )
    assert rejected.status_code == 403
    assert credentials.store.items == {"api.setup_token": SETUP}
    assert "rejected-credential-canary" not in rejected.text


def test_external_route_remains_visible_without_a_credential_mutation_surface():
    client, _, credentials, _ = setup_app()
    state = next(
        provider
        for provider in client.get("/v1/ui/setup/apis", headers=headers()).json()["providers"]
        if provider["id"] == "chatgpt"
    )
    assert state["status"] == "external" and not state["editable"]
    assert state["configurationSchema"] == []
    saved = client.put(
        "/v1/ui/setup/apis/chatgpt",
        headers=headers(),
        json={"values": {"api_key": "consumer-token-canary"}, "confirm": True, "replace": False},
    )
    deleted = client.request(
        "DELETE", "/v1/ui/setup/apis/chatgpt", headers=headers(), json={"confirm": True}
    )
    assert saved.status_code == deleted.status_code == 403
    assert credentials.store.items == {"api.setup_token": SETUP}
    assert "consumer-token-canary" not in saved.text


@pytest.mark.parametrize(
    "values",
    [
        '"api_key":"first-canary","api_key":"second-canary","account_id":"account"',
        '"api_key":"first-canary","account_id":"first","account_id":"second"',
    ],
)
def test_duplicate_nested_values_are_rejected_before_either_vault_write(values):
    client, _, credentials, _ = setup_app()
    document = '{"values":{' + values + '},"confirm":true,"replace":false}'
    rejected = client.put(
        "/v1/ui/setup/apis/cloudflare",
        headers={**headers(), "content-type": "application/json"},
        content=document.encode(),
    )
    assert rejected.status_code == 403
    assert credentials.store.items == {"api.setup_token": SETUP}
    assert "first-canary" not in rejected.text and "second-canary" not in rejected.text


def test_endpoint_query_credentials_are_rejected_before_saving_token_or_options():
    client, _, credentials, _ = setup_app()
    secret = "endpoint-credential-canary"
    rejected = client.put(
        "/v1/ui/setup/apis/ollama-local",
        headers=headers(),
        json={
            "values": {
                "api_key": secret,
                "endpoint_url": "https://host.example/api?token=" + secret,
            },
            "confirm": True,
            "replace": False,
        },
    )
    assert rejected.status_code == 403
    assert credentials.store.items == {"api.setup_token": SETUP}
    assert secret not in rejected.text and "host.example" not in rejected.text


@pytest.mark.parametrize("chunked", [False, True])
def test_combined_configuration_body_limit_applies_before_service_or_vault_writes(chunked):
    client, service, credentials, _ = setup_app()
    service.configure = lambda *_args, **_kwargs: pytest.fail(
        "Oversized bodies must stop at HTTP parsing"
    )
    raw = json.dumps(
        {
            "values": {
                "api_key": "a" * 4096,
                "endpoint_url": "https://host.example/" + "b" * 4096,
                "api_name": "c" * 4096,
            },
            "confirm": True,
            "replace": False,
        }
    ).encode()
    assert len(raw) > 12288
    rejected = client.put(
        "/v1/ui/setup/apis/ollama-local",
        headers={**headers(), "content-type": "application/json"},
        content=iter((raw[:4096], raw[4096:8192], raw[8192:])) if chunked else raw,
    )
    assert rejected.status_code == 403
    assert credentials.store.items == {"api.setup_token": SETUP}


def test_browser_approval_host_proof_requires_setup_and_exact_workspace(monkeypatch):
    from potbot.tools.browser_approval_proof import APPROVAL_KEY_ENV, verify_browser_approval

    key = "A" * 64
    monkeypatch.setenv(APPROVAL_KEY_ENV, key)
    client, _, _, calls = setup_app()
    path = "/v1/ui/setup/browser-approval-proof"
    body = {"id": "1" * 32, "decision": "approve", "revision": 0, "confirm": True}
    for supplied in (headers(admin=False), headers(origin=False), headers(workspace=False)):
        assert client.post(path, headers=supplied, json=body).status_code == 403
    assert client.post(path, headers=headers(), json={**body, "confirm": False}).status_code == 403
    result = client.post(path, headers=headers(), json=body)
    assert result.status_code == 200
    data = result.json()
    assert set(data) == {"workspaceId", "issued", "proof"}
    assert SETUP not in result.text and key not in result.text
    workspace = calls[-1].workspace_id
    assert data["workspaceId"] == str(workspace)
    verify_browser_approval(key, workspace, body["id"], 0, "approve", data["issued"], data["proof"])
    for bad in [
        (uuid4(), body["id"], 0, "approve"),
        (workspace, "2" * 32, 0, "approve"),
        (workspace, body["id"], 1, "approve"),
        (workspace, body["id"], 0, "decline"),
    ]:
        with pytest.raises(ScopeDeniedError):
            verify_browser_approval(key, *bad, data["issued"], data["proof"])
    with pytest.raises(ScopeDeniedError):
        verify_browser_approval(
            key,
            workspace,
            body["id"],
            0,
            "approve",
            data["issued"],
            data["proof"],
            now=data["issued"] + 31,
        )
    monkeypatch.setenv(APPROVAL_KEY_ENV, "B" * 64)
    with pytest.raises(ScopeDeniedError):
        verify_browser_approval(
            "B" * 64, workspace, body["id"], 0, "approve", data["issued"], data["proof"]
        )
