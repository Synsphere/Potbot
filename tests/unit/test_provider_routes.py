"""Universal route setup uses exact schemas and the existing host credential vault."""

from __future__ import annotations

import json

import httpx
import pytest
from flowproviders import UniversalProviderClient, access_routes, list_providers

from potbot.api import ui_api_setup
from potbot.api.ui_api_setup import ApiSetupCredentials
from potbot.credentials import CredentialStore, service_credential_names
from potbot.domain.errors import CapabilityUnavailableError, DomainError, InvalidInputError
from potbot.models.compatible_services import CompatibleService
from potbot.provider_routes import load_options, option_account
from potbot.service_credentials import ServiceCredentials


class Vault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[service, account] = value

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


@pytest.fixture
def setup():
    credentials = ServiceCredentials(environment={}, store=CredentialStore(backend=Vault()))
    service = ApiSetupCredentials(credentials)
    return service, credentials


def test_all_profiles_and_every_offer_are_detected_without_inference_permission(setup):
    service, _ = setup
    records = service.catalog()["providers"]
    assert {record["id"] for record in records} == {spec.id for spec in list_providers()}
    assert sorted(route["id"] for record in records for route in record["routes"]) == sorted(
        route["route_id"] for route in access_routes()
    )
    for record in records:
        if record["access"] == "mcp":
            assert record["authType"] == "access_token"
            assert not record["reasoningSupported"]
        if not record["configurationSchema"]:
            assert not record["editable"]
            assert not record["configured"]
            assert not record["modelDiscoverySupported"]
    assert len(json.dumps(service.catalog())) < 512 * 1024


@pytest.mark.parametrize("provider", ["groq", "cloudflare", "meshy-mcp", "ideogram-mcp"])
def test_native_credential_slots_are_dynamic_canonical_and_value_blind(setup, provider):
    service, credentials = setup
    values = {"api_key": "route-secret-canary"}
    if provider == "cloudflare":
        values["account_id"] = "account_123"
    saved = service.configure(provider, values, confirm=True, replace=False)
    assert saved["configured"] and saved["credentialConfigured"]
    assert credentials.resolve(f"secret://providers/{provider}") == "route-secret-canary"
    assert "route-secret-canary" not in json.dumps(service.catalog())
    assert f"providers.{provider}" in service_credential_names()
    with pytest.raises(DomainError):
        service.put(provider, "rotation", confirm=True, replace=False)
    service.put(provider, "rotation", confirm=True, replace=True)
    deleted = service.delete(provider, confirm=True)
    assert deleted["deleted"] and not deleted["credentialConfigured"]
    assert credentials.store.get(f"providers.{provider}") is None
    if provider == "cloudflare":
        assert deleted["configuration"] == {"account_id": "account_123"}


@pytest.mark.parametrize(
    "name",
    [
        "providers.not-installed",
        "providers.chatgpt",
        "providers.groq/../openai",
        "providers.nvidia-nim",
        "provider_options.openai",
        "provider_options.not-installed",
    ],
)
def test_native_vault_rejects_unknown_alias_external_and_nonexistent_option_slots(setup, name):
    _, credentials = setup
    with pytest.raises(InvalidInputError):
        credentials.store.set(name, "never-written")


def test_required_options_persist_restart_and_omitted_token_preserves_secret(setup):
    service, credentials = setup
    with pytest.raises(InvalidInputError):
        service.configure("cloudflare", {"api_key": "secret"}, confirm=True, replace=False)
    assert credentials.store.get("providers.cloudflare") is None
    saved = service.configure(
        "cloudflare", {"api_key": "secret", "account_id": "first"}, confirm=True, replace=False
    )
    assert saved["configuration"] == {"account_id": "first"}
    restarted = ApiSetupCredentials(credentials)
    result = restarted.configure(
        "cloudflare", {"account_id": "second"}, confirm=True, replace=False
    )
    assert result["configured"] and result["configuration"] == {"account_id": "second"}
    assert credentials.provider_options("cloudflare") == {"account_id": "second"}
    assert credentials.store.get("providers.cloudflare") == "secret"
    assert "secret" not in credentials.store.get("provider_options.cloudflare")


def test_environment_token_allows_public_options_but_not_ineffective_key_edits(setup):
    service, credentials = setup
    credentials.environment["CLOUDFLARE_API_TOKEN"] = "environment-secret"
    state = service._state("cloudflare")
    assert state["status"] == "configuration_required"
    assert state["configurationEditable"] and not state["credentialEditable"]
    saved = service.configure("cloudflare", {"account_id": "account"}, confirm=True, replace=False)
    assert saved["configured"] and saved["source"] == "environment"
    with pytest.raises(DomainError):
        service.configure(
            "cloudflare", {"api_key": "wrong", "account_id": "changed"}, confirm=True, replace=True
        )
    assert credentials.provider_options("cloudflare") == {"account_id": "account"}
    assert credentials.store.get("providers.cloudflare") is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://user:password@example.com/api",
        "https://example.com/api?token=secret",
        "https://example.com/api#secret",
        "http://example.com/api",
        "https://example.com/api/%252e%252e/escape",
        "file:///private",
        "http://localhost:11434",
    ],
)
def test_invalid_endpoints_never_save_options_or_credentials(setup, endpoint):
    service, credentials = setup
    with pytest.raises(DomainError):
        service.configure(
            "ollama-local",
            {"endpoint_url": endpoint, "api_key": "sentinel"},
            confirm=True,
            replace=False,
        )
    assert credentials.store.get("provider_options.ollama-local") is None
    assert credentials.store.get("providers.ollama-local") is None


def test_gradio_requires_a_valid_api_name_and_optional_auth(setup):
    service, credentials = setup
    provider = next(spec.id for spec in list_providers() if spec.adapter == "gradio")
    for name in (None, "../../bad?token=value", "/nested/path", ""):
        values = {"endpoint_url": "https://example.hf.space"}
        if name is not None:
            values["api_name"] = name
        with pytest.raises(InvalidInputError):
            service.configure(provider, values, confirm=True, replace=False)
        assert credentials.store.get(option_account(provider)) is None
    state = service.configure(
        provider,
        {"endpoint_url": "https://example.hf.space", "api_name": "/predict"},
        confirm=True,
        replace=False,
    )
    assert state["configured"] and state["status"] == "ready"
    assert credentials.resolve_route_secret(f"secret://providers/{provider}") is None


def test_stored_configuration_revalidated_and_secrets_never_projected(setup):
    service, credentials = setup
    credentials.store.set("provider_options.cloudflare", '{"api_key":"untrusted-secret"}')
    with pytest.raises(InvalidInputError):
        load_options("cloudflare", credentials.store)
    state = service._state("cloudflare")
    assert state["status"] == "invalid_configuration" and state["configuration"] == {}
    assert state["configurationEditable"]
    assert "untrusted-secret" not in json.dumps(state)
    repaired = service.configure(
        "cloudflare", {"account_id": "repaired"}, confirm=True, replace=False
    )
    assert repaired["configuration"] == {"account_id": "repaired"}
    assert repaired["status"] == "missing"


def test_operator_compatible_destination_is_immutable_and_legacy_invalidation_scoped(setup):
    _, credentials = setup
    changed = []
    service = ApiSetupCredentials(
        credentials,
        changed=changed.append,
        compatible_services=(CompatibleService("compatible-example", "https://example.com/v1"),),
    )
    state = service.put("compatible-example", "secret", confirm=True, replace=False)
    assert state["configuration"]["base_url"] == "https://example.com/v1"
    assert not state["configurationEditable"]
    assert changed == ["compatible-example"]
    with pytest.raises(InvalidInputError):
        service.configure(
            "compatible-example",
            {"base_url": "https://elsewhere.example/v1"},
            confirm=True,
            replace=False,
        )
    service.put("groq", "another-secret", confirm=True, replace=False)
    assert changed == ["compatible-example"]


@pytest.mark.parametrize(
    "provider,endpoint",
    [
        ("groq", "https://api.groq.com/openai/v1/models"),
        ("kilo", "https://ai-gateway.kilo.ai/api/v1/models"),
        ("ollama-local", "http://127.0.0.1:11434/api/tags"),
    ],
)
def test_metadata_probe_get_only_and_optional_auth_is_anonymous(
    setup, monkeypatch, provider, endpoint
):
    service, credentials = setup
    if provider == "groq":
        service.put(provider, "metadata-key", confirm=True, replace=False)
    if provider == "ollama-local":
        service.configure(
            provider, {"endpoint_url": "http://127.0.0.1:11434"}, confirm=True, replace=False
        )
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and str(request.url) == endpoint
        assert request.headers.get("authorization") == (
            "Bearer metadata-key" if provider == "groq" else None
        )
        return httpx.Response(200, json={"data": [{"id": "catalog-only"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        monkeypatch.setattr(
            ui_api_setup,
            "UniversalProviderClient",
            lambda resolver, **options: UniversalProviderClient(resolver, client=http, **options),
        )
        result = service.test(
            provider, lambda: pytest.fail("Must not enter legacy model directory")
        )
    assert result == {"id": provider, "verified": True, "status": "reachable", "modelCount": 1}
    assert len(requests) == 1


def test_invalid_optional_credential_does_not_downgrade_to_anonymous(setup):
    service, credentials = setup
    credentials.environment["KILO_API_KEY"] = "contains space"
    assert not service._state("kilo")["configured"]
    with pytest.raises(CapabilityUnavailableError):
        credentials.resolve_route_secret("secret://providers/kilo")


@pytest.mark.parametrize(
    "encoded", ["credential-canary", "credential%2Dcanary", "Y3JlZGVudGlhbC1jYW5hcnk="]
)
def test_secret_in_public_endpoint_rejected_before_save_and_hidden_on_read(setup, encoded):
    service, credentials = setup
    options = {"endpoint_url": "https://example.invalid/" + encoded}
    with pytest.raises(InvalidInputError):
        service.configure(
            "ollama-local", {**options, "api_key": "credential-canary"}, confirm=True, replace=False
        )
    assert credentials.store.get("providers.ollama-local") is None
    assert credentials.store.get("provider_options.ollama-local") is None
    credentials.store.set("providers.ollama-local", "credential-canary")
    credentials.store.set("provider_options.ollama-local", json.dumps(options))
    result = service._state("ollama-local")
    assert result["status"] == "invalid_configuration" and result["configuration"] == {}
    assert encoded not in json.dumps(result)
    with pytest.raises(DomainError):
        service.delete("ollama-local", confirm=True)
    # The CLI uses the same CredentialStore; neither removal nor rotation may
    # drop the comparison material and expose a corrupt public record later.
    with pytest.raises(InvalidInputError):
        credentials.store.delete("providers.ollama-local")
    with pytest.raises(InvalidInputError):
        credentials.store.set("providers.ollama-local", "replacement-credential")
    assert encoded not in json.dumps(service._state("ollama-local"))
    service.configure(
        "ollama-local", {"endpoint_url": "http://127.0.0.1:11434"}, confirm=True, replace=False
    )
    assert service.delete("ollama-local", confirm=True)["status"] == "ready"


def test_non_metadata_routes_are_never_probed_or_promoted(setup):
    service, _ = setup
    service.probe = lambda *_: pytest.fail("No inference or tool calls for setup probes")
    for provider in ("chatgpt", "meshy-mcp", "fal", "firefly"):
        assert service.test(provider) == {
            "id": provider,
            "verified": False,
            "status": "unsupported",
        }



def test_complete_configure_cannot_report_success_after_vault_slot_disappears():
    class VanishingVault(Vault):
        def __init__(self):
            super().__init__()
            self.written_secret = None
            self.reads_since_write = 0

        def set_password(self, service, account, value):
            super().set_password(service, account, value)
            if account.endswith("providers.cloudflare"):
                self.written_secret = (service, account)
                self.reads_since_write = 0

        def get_password(self, service, account):
            if (service, account) == self.written_secret:
                self.reads_since_write += 1
                if self.reads_since_write > 1:
                    self.values.pop((service, account), None)
            return super().get_password(service, account)

    credentials = ServiceCredentials(environment={}, store=CredentialStore(backend=VanishingVault()))
    service = ApiSetupCredentials(credentials)
    with pytest.raises(CapabilityUnavailableError, match="persistence was not confirmed"):
        service.configure("cloudflare", {"api_key": "secret", "account_id": "account"},
                          confirm=True, replace=False)
    assert not service._state("cloudflare")["configured"]
    # A partial, non-secret repair may still be acknowledged on its own terms.
    repaired = service.configure("cloudflare", {"account_id": "repaired"}, confirm=True, replace=False)
    assert repaired["configuration"] == {"account_id": "repaired"}
    assert repaired["status"] == "missing"
