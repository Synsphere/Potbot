"""Bundled MCP discovery stays passive and follows the installed provider library."""

from dataclasses import replace

import pytest
from flowproviders.catalog import get_provider, list_providers
from flowproviders.configuration import configuration_schema

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import mcp_provider_catalog as catalog


def test_all_mcp_profiles_use_the_exact_library_endpoint_and_opaque_schema(monkeypatch):
    monkeypatch.setenv("RECRAFT_MCP_ACCESS_TOKEN", "credential-value-canary")
    result = catalog.available_mcp_providers()
    expected = {spec.id: spec for spec in list_providers() if spec.adapter == "mcp"}
    assert {row["id"] for row in result} == set(expected)
    assert {"recraft-mcp", "meshy-mcp", "tripo-mcp", "leonardo-mcp", "ideogram-mcp"} <= set(
        expected
    )
    assert [row["id"] for row in result] == sorted(expected)
    for row in result:
        spec = expected[row["id"]]
        assert row["endpoint"] == spec.base_url
        assert row["transport"] == "streamable_http"
        assert row["executable"] is False
        assert "tools" not in row and "models" not in row and "installed" not in row
        (field,) = row["configurationSchema"]
        assert field["secret"] and field["encrypted"]
        assert field["default"] is None
        assert field["environment_variable"] == spec.credential_env
        assert field["secret_reference"] == "secret://providers/" + spec.id
    assert "credential-value-canary" not in str(result)


def test_new_library_mcp_profile_is_discovered_without_an_application_allowlist(monkeypatch):
    provider = replace(
        get_provider("recraft-mcp"),
        id="future-mcp",
        label="Future MCP",
        base_url="https://future.example/exact/version/mcp",
    )
    (secret,) = configuration_schema("recraft-mcp")
    monkeypatch.setattr(catalog, "list_providers", lambda: (get_provider("openai"), provider))
    monkeypatch.setattr(
        catalog,
        "configuration_schema",
        lambda identity: (replace(secret, secret_reference="secret://providers/" + identity),),
    )
    result = catalog.available_mcp_providers()
    assert len(result) == 1 and result[0]["id"] == "future-mcp"
    assert result[0]["endpoint"] == "https://future.example/exact/version/mcp"
    result[0]["configurationSchema"][0]["description"] = "changed projection"
    assert (
        catalog.available_mcp_providers()[0]["configurationSchema"][0]["description"]
        == secret.description
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "http://server.example/mcp",
        "https://user:secret@server.example/mcp",
        "https://server.example/mcp?token=secret",
    ],
)
def test_credential_bearing_or_non_https_catalogue_endpoints_are_not_exposed(monkeypatch, endpoint):
    provider = replace(get_provider("recraft-mcp"), base_url=endpoint)
    monkeypatch.setattr(catalog, "list_providers", lambda: (provider,))
    with pytest.raises(CapabilityUnavailableError):
        catalog.available_mcp_providers()
