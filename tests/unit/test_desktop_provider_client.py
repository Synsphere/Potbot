"""Provider setup contract at the native boundary, without network or real credentials."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from potbot.desktop_provider_client import (
    NativeProviderClient,
    configuration_values,
    project_provider,
    project_provider_catalog,
)
from potbot.desktop_settings_client import (
    NativeConnection,
    NativeSettingsClient,
    NativeSettingsError,
)


def provider_record(identifier="groq", **changes):
    variable = identifier.upper().replace("-", "_") + "_API_KEY"
    return {
        "id": identifier,
        "label": identifier,
        "configured": False,
        "status": "missing",
        "source": None,
        "editable": True,
        "environmentVariable": variable,
        "credentialConfigured": False,
        "credentialEditable": True,
        "configurationEditable": True,
        "access": "api",
        "adapter": "openai",
        "operations": ["chat"],
        "docsUrl": "https://provider.example/docs",
        "notes": "Account eligibility must be checked.",
        "authType": "api_key",
        "credentialLabel": "API key",
        "configuration": {},
        "routes": [],
        "modelDiscoverySupported": True,
        "reasoningSupported": True,
        "configurationSchema": [
            {
                "name": "api_key",
                "kind": "string",
                "description": "Provider credential",
                "required": True,
                "secret": True,
                "encrypted": True,
                "environment_variable": variable,
                "secret_reference": "secret://providers/" + identifier,
                "default": None,
                "choices": [],
            }
        ],
        **changes,
    }


def public_field(name, kind="string", required=True):
    return {
        "name": name,
        "kind": kind,
        "description": name,
        "required": required,
        "secret": False,
        "encrypted": False,
        "environment_variable": None,
        "secret_reference": None,
        "default": None,
        "choices": [],
    }


def catalog_record(providers):
    return {
        "schema": "potbot-api-setup/v1",
        "scope": "operator_credential_profile",
        "profile": "fixture",
        "storage": "native_os_credential_vault",
        "secretsExposed": False,
        "providers": providers,
    }


class ProviderFixture:
    def __init__(self):
        source = Path(__file__).resolve().parents[2] / "frontend/tests/fixtures/settings-http.json"
        self.scope = json.loads(source.read_text())["catalogue"]
        cloudflare = provider_record("cloudflare")
        cloudflare["configurationSchema"].append(public_field("account_id"))
        local = provider_record(
            "ollama-local", access="local", adapter="ollama", authType="optional"
        )
        local["configurationSchema"][0]["required"] = False
        local["configurationSchema"].append(public_field("endpoint_url", "url"))
        self.catalog = catalog_record(
            [
                cloudflare,
                local,
                provider_record(
                    "meshy-mcp",
                    access="mcp",
                    adapter="mcp",
                    operations=["tool_call"],
                    authType="access_token",
                    credentialLabel="OAuth access token",
                    modelDiscoverySupported=False,
                    reasoningSupported=False,
                    routes=[
                        {
                            "id": "meshy-free",
                            "label": "Meshy Free Studio",
                            "access": "mcp",
                            "entitlement": "Eligible Studio credits",
                            "constraints": "Download limits apply.",
                            "link": "https://provider.example/free",
                        }
                    ],
                ),
                provider_record(
                    "external-chat",
                    access="web",
                    adapter="external",
                    status="external",
                    authType="none",
                    configurationSchema=[],
                    environmentVariable=None,
                    editable=False,
                    credentialEditable=False,
                    configurationEditable=False,
                    modelDiscoverySupported=False,
                    reasoningSupported=False,
                ),
            ]
        )
        self.calls = []
        self.secrets = {}
        self.fail_write = False

    def client(self, setup=lambda: "fixture-setup-" * 4):
        return NativeSettingsClient(
            NativeConnection(
                self.scope["workspaceId"],
                "Fixture workspace",
                "http://127.0.0.1:8765",
                "fixture-workspace-token-" * 3,
                principal_id=self.scope["principalId"],
                setup=setup,
            ),
            self.transport,
        )

    def transport(self, method, url, headers, body):
        value = json.loads(body) if body else None
        self.calls.append((method, url, headers, value))
        if url.endswith("/settings/catalogue"):
            return 200, json.dumps(self.scope).encode()
        if method == "GET":
            return 200, json.dumps(self.catalog).encode()
        if self.fail_write:
            raise OSError("private transport diagnostic with a secret")
        identifier = url.rsplit("/", 1)[-1]
        row = next(item for item in self.catalog["providers"] if item["id"] == identifier)
        if method == "PUT":
            fields = value["values"]
            if "api_key" in fields:
                self.secrets[identifier] = fields["api_key"]
                row.update(credentialConfigured=True, source="native_vault")
            row["configuration"].update(
                {key: val for key, val in fields.items() if key != "api_key"}
            )
            row.update(configured=True, status="configured")
        elif method == "DELETE":
            self.secrets.pop(identifier, None)
            row.update(credentialConfigured=False, configured=False, source=None, status="missing")
        return 200, json.dumps(row).encode()


def test_native_dynamic_inventory_projection_is_secret_blind():
    providers = [provider_record("provider-" + str(index)) for index in range(135)]
    providers[0]["key"] = "never-return-this-secret"
    result = project_provider_catalog(catalog_record(providers), "workspace")
    assert len(result["providers"]) == 135
    assert "never-return-this-secret" not in json.dumps(result)
    assert "secret://" not in json.dumps(result)


@pytest.mark.parametrize(
    "mutation",
    [
        {"configuration": {"api_key": "unexpected-secret"}},
        {"docsUrl": "javascript:alert(1)"},
        {"id": "../provider"},
        {"environmentVariable": "WRONG_VARIABLE"},
    ],
)
def test_native_projection_rejects_secret_values_or_unsafe_metadata(mutation):
    with pytest.raises(NativeSettingsError, match="invalid scoped response"):
        project_provider({**provider_record(), **mutation})


def test_native_projection_rejects_secret_literal_default():
    record = provider_record()
    record["configurationSchema"][0]["default"] = "not-allowed"
    with pytest.raises(NativeSettingsError):
        project_provider(record)


def test_native_configuration_values_keep_omitted_secret_and_allow_optional_local_auth():
    fixture = ProviderFixture()
    cloudflare, local = fixture.catalog["providers"][:2]
    cloudflare["credentialConfigured"] = True
    assert configuration_values(cloudflare, {"account_id": "new-account", "api_key": ""}) == {
        "account_id": "new-account"
    }
    assert configuration_values(local, {"endpoint_url": "http://127.0.0.1:11434"}) == {
        "endpoint_url": "http://127.0.0.1:11434"
    }
    cloudflare["credentialEditable"] = False
    assert configuration_values(
        cloudflare, {"account_id": "new-account", "api_key": "ignored"}
    ) == {"account_id": "new-account"}
    cloudflare["credentialEditable"], cloudflare["configurationEditable"] = True, False
    assert configuration_values(
        cloudflare, {"api_key": "replacement", "account_id": "ignored"}
    ) == {"api_key": "replacement"}


def test_native_provider_client_pins_principal_and_keeps_setup_capability_out_of_projection():
    fixture = ProviderFixture()
    client = NativeProviderClient(fixture.client(), fixture.scope["principalId"])
    result = client.read()
    assert len(result["providers"]) == 4
    assert fixture.calls[0][1].endswith("/settings/catalogue")
    assert fixture.calls[1][2]["X-Potbot-Setup-Token"] == "fixture-setup-" * 4
    assert "fixture-setup-" not in json.dumps(result)
    assert fixture.calls[1][2]["Origin"] == "http://127.0.0.1:3100"
    with pytest.raises(NativeSettingsError):
        NativeProviderClient(
            fixture.client(setup=lambda: None), fixture.scope["principalId"]
        ).read()


def test_native_save_remove_retain_public_options_without_echoing_secret():
    fixture = ProviderFixture()
    client = NativeProviderClient(fixture.client(), fixture.scope["principalId"])
    provider = client.read()["providers"][0]
    saved = client.save(provider, {"api_key": "private-token", "account_id": "account"})
    assert fixture.secrets["cloudflare"] == "private-token"
    assert "private-token" not in json.dumps(saved)
    removed = client.remove(saved)
    assert removed["configuration"] == {"account_id": "account"}
    assert not removed["credentialConfigured"]


def test_native_repair_approves_replacing_an_invalid_existing_vault_entry():
    fixture = ProviderFixture()
    fixture.catalog["providers"][0].update(
        status="invalid_configuration", source="native_vault", credentialConfigured=False
    )
    client = NativeProviderClient(fixture.client(), fixture.scope["principalId"])
    provider = client.read()["providers"][0]
    client.save(provider, {"api_key": "replacement-token", "account_id": "repaired-account"})
    submitted = next(call[3] for call in fixture.calls if call[0] == "PUT")
    assert submitted["replace"] is True


def test_native_client_drops_private_transport_errors_and_blocks_unsupported_model_probe():
    fixture = ProviderFixture()
    client = NativeProviderClient(fixture.client(), fixture.scope["principalId"])
    provider = copy.deepcopy(client.read()["providers"][0])
    fixture.fail_write = True
    with pytest.raises(NativeSettingsError) as error:
        client.save(provider, {"api_key": "private-token", "account_id": "account"})
    assert "private" not in str(error.value)
    provider["modelDiscoverySupported"] = False
    count = len(fixture.calls)
    with pytest.raises(NativeSettingsError):
        client.discover(provider)
    assert len(fixture.calls) == count



@pytest.mark.parametrize("stale_write", [False, True])
def test_native_save_never_acknowledges_missing_or_stale_provider_configuration(stale_write):
    fixture = ProviderFixture()
    client = NativeProviderClient(fixture.client(), fixture.scope["principalId"])
    provider = client.read()["providers"][0]
    original = fixture.transport

    def transport(method, url, headers, body):
        status, raw = original(method, url, headers, body)
        if method == "PUT":
            row = fixture.catalog["providers"][0]
            row.update(configured=False, status="missing", source=None, credentialConfigured=False)
            row["configuration"].clear()
            fixture.secrets.clear()
            if stale_write:
                raw = json.dumps(row).encode()
        return status, raw

    client.client.transport = transport
    with pytest.raises(NativeSettingsError, match="No success has been confirmed"):
        client.save(provider, {"api_key": "private-token", "account_id": "account"})
    assert sum(method == "PUT" for method, *_ in fixture.calls) == 1
    assert not client.read()["providers"][0]["configured"]
