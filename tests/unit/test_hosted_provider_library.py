"""Standalone adapter contracts, pricing, secret handling and transport safety."""

import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from flowproviders import (
    PROVIDERS,
    CatalogModel,
    CompatibleService,
    EncryptedSecretStore,
    HostedProviderClient,
    ModelPrice,
    PriceBook,
    ProviderConfiguration,
    ProviderRequest,
    ProviderSelection,
    configuration_schema,
    provider_definition,
)
from flowproviders.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    ScopeDeniedError,
)
from flowproviders.pricing import xai_catalog_price


def test_isolated_worker_uses_the_same_error_and_hash_contract(tmp_path):
    from flowproviders.errors import ErrorCode
    from flowproviders.serialization import content_hash

    from potbot.domain import errors
    from potbot.tools.coding_sandbox import package

    assert errors.InvalidInputError is InvalidInputError
    worker = tmp_path / "worker.pyz"
    package(worker)
    program = """
import json, sys
sys.path.insert(0, sys.argv[1])
from potbot.domain.errors import ErrorCode, InvalidInputError
from potbot.domain.serialization import content_hash

try:
    content_hash(float("nan"))
except InvalidInputError as exc:
    assert exc.code == ErrorCode.INVALID_INPUT
else:
    raise AssertionError("worker accepted non-finite JSON")
print(json.dumps([[c.value for c in ErrorCode], content_hash({"z": [True, None], "a": 3})]))
"""
    output = subprocess.check_output(
        [sys.executable, "-I", "-S", "-B", "-c", program, str(worker)],
        cwd=tmp_path,
        timeout=20,
    )
    assert json.loads(output) == [
        [code.value for code in ErrorCode],
        content_hash({"z": [True, None], "a": 3}),
    ]


def test_provider_schemas_and_fixed_routes():
    for provider in PROVIDERS:
        definition = provider_definition(provider)
        assert definition.origin.startswith("https://")
        assert definition.catalog_url.startswith("https://")
        (field,) = configuration_schema(provider)
        assert field.name == "api_key" and field.secret and field.encrypted
        assert field.secret_reference == f"secret://providers/{provider}"
        assert field.default is None
    service = CompatibleService("compatible-example", "https://example.com/v1")
    assert provider_definition(service.id, service).catalog_url == service.base_url + "/models"
    assert {f.name for f in configuration_schema(service.id)} == {
        "api_key",
        "base_url",
        "output_limit_field",
    }
    with pytest.raises(ScopeDeniedError):
        provider_definition(service.id)
    with pytest.raises(InvalidInputError):
        provider_definition("openai", service)
    with pytest.raises(InvalidInputError):
        provider_definition("ollama")


@pytest.mark.parametrize("provider", PROVIDERS)
def test_discovery_is_get_only_and_bound(provider):
    definition = provider_definition(provider)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.headers[definition.auth_header] == definition.auth_prefix + "dummy-key"
        record = {"name": "models/test-model"} if provider == "gemini" else {"id": "test-model"}
        return httpx.Response(200, json={definition.catalog_records: [record]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = HostedProviderClient(lambda _: "dummy-key", http_client=http)
        adapter = client.adapter(provider)
        models = adapter.list_models()
        assert len(models) == 1 and models[0].model == "test-model"
        assert adapter.get_model_cost("test-model", catalog=models) is None
        assert len(requests) == 1
        assert str(requests[0].url).split("?")[0] == definition.catalog_url
        with pytest.raises(ScopeDeniedError):
            list(
                adapter.stream(
                    ProviderRequest(ProviderSelection(provider, "test-model"), "hello"), uuid4()
                )
            )
        assert len(requests) == 1


def test_prices_are_exact_and_unknown_is_not_free():
    price = xai_catalog_price(
        {"prompt_text_token_price": 20000, "completion_text_token_price": 100000}
    )
    assert price is not None
    assert price.input_microunits_per_million == 2_000_000
    assert price.output_microunits_per_million == 10_000_000
    assert price.estimate(1000, 100) == 3000
    assert xai_catalog_price({}) is None
    incomplete = xai_catalog_price({"prompt_text_token_price": 20000})
    assert incomplete is not None and incomplete.estimate(1000, 1) is None
    quote = ModelPrice(
        1_000_000, 4_000_000, "rate_card", "2026-12-01T00:00:00Z", "https://example.com/prices"
    )
    book = PriceBook({("gemini", "example-model"): quote})
    client = HostedProviderClient(lambda _: "dummy-key")
    try:
        adapter = client.adapter("gemini", prices=book)
        record = CatalogModel("gemini", "example-model", "Example", True)
        assert adapter.get_model_cost("example-model", catalog=[record]) == quote
        assert adapter.get_model_cost("different-model", catalog=[record]) is None
        assert (
            adapter.get_model_cost(
                "example-model", catalog=[CatalogModel("openai", "example-model", "Example", True)]
            )
            is None
        )
    finally:
        client.close()
    with pytest.raises(InvalidInputError):
        PriceBook({("gemini", "*"): quote})
    with pytest.raises(InvalidInputError):
        ModelPrice(-1, 0, "rate_card", "2026-12-01T00:00:00Z", "https://example.com/prices")


def test_catalogue_prices_normalized_through_adapter():
    row = {
        "id": "grok-example",
        "prompt_text_token_price": 20000,
        "completion_text_token_price": 100000,
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": [row]}))
    ) as http:
        client = HostedProviderClient(lambda _: "dummy-key", http_client=http)
        adapter = client.adapter("xai")
        models = adapter.list_models()
        price = adapter.get_model_cost("grok-example", catalog=models)
        assert price is not None and price.source == "provider_catalog"
        assert models[0].to_dict()["pricing"]["currency"] == "USD"


def test_encrypted_configuration_is_value_blind(tmp_path: Path, monkeypatch):
    fernet = pytest.importorskip("cryptography.fernet")
    key = fernet.Fernet.generate_key()
    directory = tmp_path / "vault"
    store = EncryptedSecretStore(directory, key)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    value = "test-secret-never-serialize"
    config = ProviderConfiguration.configure("openai", {"api_key": value}, store=store)
    assert config.resolve_secret("secret://providers/openai") == value
    assert value not in repr(config) and value not in json.dumps(config.to_dict())
    files = list(directory.glob("*.secret"))
    assert len(files) == 1 and value.encode() not in files[0].read_bytes()
    assert EncryptedSecretStore(directory, key).get("providers.openai") == value
    monkeypatch.setenv("OPENAI_API_KEY", "override")
    assert config.resolve_secret("secret://providers/openai") == "override"
    assert store.get("providers.openai") == value
    with pytest.raises(CapabilityUnavailableError):
        config.resolve_secret("secret://providers/gemini")
    with pytest.raises(InvalidInputError):
        ProviderConfiguration.configure(
            "openai", {"base_url": "https://evil.invalid", "api_key": "different"}, store=store
        )
    assert store.get("providers.openai") == value
    files[0].write_bytes(b"tampered")
    with pytest.raises(CapabilityUnavailableError):
        store.get("providers.openai")
    assert store.delete("providers.openai") and not store.delete("providers.openai")
