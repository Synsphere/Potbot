"""Bounded, secret-blind native client for the shared provider setup service."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from potbot.desktop_settings_client import (
    NativeSettingsClient,
    NativeSettingsError,
    _json,
    _object,
    _text,
    _token,
    http_transport,
)

MAX_RESPONSE = 1048576
_STATES = {
    "configured",
    "missing",
    "invalid_environment",
    "invalid_vault",
    "vault_unavailable",
    "configuration_required",
    "invalid_configuration",
    "ready",
    "external",
    "unavailable",
    "retired",
}
_RESULTS = {
    "reachable",
    "not_configured",
    "authentication_rejected",
    "rate_limited",
    "provider_unavailable",
    "unsupported",
}


def _identifier(value: Any) -> str:
    identifier = _text(value, 100)
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", identifier):
        raise ValueError
    return identifier


def _flag(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError
    return value


def _choice(value: Any, choices: set[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError
    return value


def _list(value: Any, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError
    return value


def _environment(value: Any) -> str | None:
    if value is None:
        return None
    variable = _text(value, 120)
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", variable):
        raise ValueError
    return variable


def _link(value: Any) -> str:
    link = _text(value, 2048)
    parsed = urlsplit(link)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError
    return link


def _field(value: Any) -> dict[str, Any]:
    row = _object(value)
    name = _text(row["name"], 80)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ValueError
    secret, encrypted = _flag(row["secret"]), _flag(row["encrypted"])
    if secret and (not encrypted or row["default"] is not None):
        raise ValueError
    kind = _choice(row["kind"], {"string", "url", "choice"})
    choices = [_text(item, 256) for item in _list(row["choices"], 100)]
    default = None if row["default"] is None else _text(row["default"], 4096, True)
    if (
        len(set(choices)) != len(choices)
        or kind == "choice"
        and (not choices or default is not None and default not in choices)
    ):
        raise ValueError
    return {
        "name": name,
        "kind": kind,
        "description": _text(row["description"], 1024),
        "required": _flag(row["required"]),
        "secret": secret,
        "encrypted": encrypted,
        "environment_variable": _environment(row["environment_variable"]),
        "default": default,
        "choices": choices,
    }


def project_provider(raw: Any) -> dict[str, Any]:
    """Project declared public options, dropping opaque vault refs and unknown fields."""
    try:
        row = _object(raw)
        schema = [_field(item) for item in _list(row["configurationSchema"], 32)]
        fields = {item["name"]: item for item in schema}
        if len(fields) != len(schema):
            raise ValueError
        configuration = {}
        for name, value in _object(row["configuration"]).items():
            if name not in fields or fields[name]["secret"]:
                raise ValueError
            value = _text(value, 4096, True)
            if fields[name]["kind"] == "choice" and value not in fields[name]["choices"]:
                raise ValueError
            configuration[name] = value
        variable = _environment(row["environmentVariable"])
        credential = fields.get("api_key")
        if credential and (
            not credential["secret"] or credential["environment_variable"] != variable
        ):
            raise ValueError
        routes = []
        for item in _list(row["routes"], 256):
            route = _object(item)
            routes.append(
                {
                    "id": _text(route["id"], 160),
                    "label": _text(route["label"], 240),
                    "access": _text(route["access"], 80),
                    "entitlement": _text(route["entitlement"], 1024, True),
                    "constraints": _text(route["constraints"], 4096, True),
                    "link": _link(route["link"]),
                }
            )
        if len({item["id"] for item in routes}) != len(routes):
            raise ValueError
        operations = [_text(item, 80) for item in _list(row["operations"], 64)]
        if len(set(operations)) != len(operations):
            raise ValueError
        return {
            "id": _identifier(row["id"]),
            "label": _text(row["label"], 240),
            "configured": _flag(row["configured"]),
            "status": _choice(row["status"], _STATES),
            "source": None
            if row["source"] is None
            else _choice(row["source"], {"native_vault", "environment"}),
            "editable": _flag(row["editable"]),
            "environmentVariable": variable,
            "credentialConfigured": _flag(row["credentialConfigured"]),
            "credentialEditable": _flag(row["credentialEditable"]),
            "configurationEditable": _flag(row["configurationEditable"]),
            "access": _text(row["access"], 80),
            "adapter": _text(row["adapter"], 80),
            "operations": operations,
            "docsUrl": None if row["docsUrl"] is None else _link(row["docsUrl"]),
            "notes": _text(row["notes"], 4096, True),
            "authType": _choice(row["authType"], {"api_key", "access_token", "optional", "none"}),
            "credentialLabel": _text(row["credentialLabel"], 120),
            "configurationSchema": schema,
            "configuration": configuration,
            "routes": routes,
            "modelDiscoverySupported": _flag(row["modelDiscoverySupported"]),
            "reasoningSupported": _flag(row["reasoningSupported"]),
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        raise NativeSettingsError("invalid_response") from None


def project_provider_catalog(raw: Any, workspace_id: str) -> dict[str, Any]:
    try:
        row = _object(raw)
        if (
            row["schema"] != "potbot-api-setup/v1"
            or row["scope"] != "operator_credential_profile"
            or row["storage"] != "native_os_credential_vault"
            or row["secretsExposed"] is not False
            or row.get("workspaceId", workspace_id) != workspace_id
        ):
            raise ValueError
        providers = [project_provider(item) for item in _list(row["providers"], 1024)]
        if not providers or len({item["id"] for item in providers}) != len(providers):
            raise ValueError
        return {
            "schema": "potbot-api-setup/v1",
            "workspaceId": workspace_id,
            "scope": "operator_credential_profile",
            "storage": "native_os_credential_vault",
            "profile": _text(row["profile"], 64),
            "secretsExposed": False,
            "providers": providers,
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        raise NativeSettingsError("invalid_response") from None


def configuration_values(provider: dict[str, Any], draft: dict[str, str]) -> dict[str, str]:
    """Prepare a deliberate update; a blank secret keeps the existing native value."""
    values = {}
    for field in provider["configurationSchema"]:
        if not provider["credentialEditable" if field["secret"] else "configurationEditable"]:
            continue
        value = draft.get(
            field["name"],
            ""
            if field["secret"]
            else provider["configuration"].get(field["name"], field["default"] or ""),
        )
        if field["secret"] and not value:
            continue
        _text(value, 4096, True)
        if field["secret"] and not re.fullmatch(r"[!-~]{1,4096}", value):
            raise ValueError("A credential must contain 1â€“4096 visible ASCII characters.")
        if not field["secret"] and field["required"] and not value:
            raise ValueError(field["name"].replace("_", " ").capitalize() + " is required.")
        if field["kind"] == "choice" and value not in field["choices"]:
            raise ValueError("Choose a valid configuration option.")
        values[field["name"]] = value
    if (
        any(field["secret"] and field["required"] for field in provider["configurationSchema"])
        and not provider["credentialConfigured"]
        and not values.get("api_key")
    ):
        raise ValueError("Enter " + provider["credentialLabel"].lower() + ".")
    return values


class NativeProviderClient:
    """Use the existing workspace connection and separate native setup capability."""

    def __init__(self, client: NativeSettingsClient, principal_id: str) -> None:
        self.client = client
        self.principal_id = principal_id

    def _request(self, method: str, provider: str | None = None, body: Any = None) -> Any:
        connection = self.client.connection
        try:
            # Pin the authenticated principal before every operator-global vault action.
            self.client.read("catalogue", self.principal_id)
            setup = _token(connection.setup())
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("setup") from None
        headers = {
            "Authorization": "Bearer " + connection.token,
            "X-Potbot-Workspace": connection.workspace_id,
            "X-Potbot-Setup-Token": setup,
            "Origin": connection.origin,
            "Accept": "application/json",
        }
        path = "/v1/ui/setup/apis"
        if provider is not None:
            try:
                path += "/" + _identifier(provider)
            except ValueError:
                raise NativeSettingsError("configuration") from None
        if method == "POST":
            path += "/test"
        encoded = None
        if body is not None:
            encoded = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
            if len(encoded) > 65536:
                raise NativeSettingsError("configuration")
            headers["Content-Type"] = "application/json"
        try:
            transport = self.client.transport
            if transport is http_transport:
                status, raw = http_transport(
                    method,
                    connection.base + path,
                    headers,
                    encoded,
                    response_limit=MAX_RESPONSE,
                    timeout=65 if method == "POST" else 12,
                )
            else:
                status, raw = transport(method, connection.base + path, headers, encoded)
            if status != 200:
                raise NativeSettingsError(
                    "conflict"
                    if status == 409
                    else "scope"
                    if status in {401, 403}
                    else "unavailable"
                )
            return _json(raw, response_limit=MAX_RESPONSE)
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("unavailable") from None

    def read(self) -> dict[str, Any]:
        return project_provider_catalog(self._request("GET"), self.client.connection.workspace_id)

    def save(self, provider: dict[str, Any], values: dict[str, str]) -> dict[str, Any]:
        raw = self._request(
            "PUT",
            provider["id"],
            {
                "values": values,
                "confirm": True,
                "replace": provider["source"] == "native_vault",
            },
        )
        result = self._mutation_result(provider, raw)
        fields = {field["name"]: field for field in provider["configurationSchema"]}
        expected_public = {
            name: value or fields[name].get("default")
            for name, value in values.items()
            if not fields[name]["secret"]
        }
        if (
            not result["configured"]
            or ("api_key" in values and not result["credentialConfigured"])
            or any(result["configuration"].get(name) != value for name, value in expected_public.items())
        ):
            raise NativeSettingsError("unavailable")
        # A success banner must reflect a fresh, scoped read after the write,
        # not merely a same-provider HTTP 200. This never retries the PUT or
        # reads the actual credential back into UI memory.
        fresh = next(
            (row for row in self.read()["providers"] if row["id"] == result["id"]),
            None,
        )
        if fresh is None or any(
            fresh[key] != result[key]
            for key in ("configured", "credentialConfigured", "source", "status", "configuration")
        ):
            raise NativeSettingsError("unavailable")
        return fresh

    def remove(self, provider: dict[str, Any]) -> dict[str, Any]:
        raw = self._request("DELETE", provider["id"], {"confirm": True})
        return self._mutation_result(provider, raw)

    @staticmethod
    def _mutation_result(provider: dict[str, Any], raw: Any) -> dict[str, Any]:
        result = project_provider(raw)
        if result["id"] != provider["id"]:
            raise NativeSettingsError("invalid_response")
        return result

    def discover(self, provider: dict[str, Any]) -> dict[str, Any]:
        if not provider["modelDiscoverySupported"]:
            raise NativeSettingsError("configuration")
        raw = self._request("POST", provider["id"], {"confirm": True})
        try:
            row = _object(raw)
            if row["id"] != provider["id"]:
                raise ValueError
            count = row.get("modelCount", 0)
            if type(count) is not int or not 0 <= count <= 10000:
                raise ValueError
            return {
                "id": provider["id"],
                "verified": _flag(row["verified"]),
                "status": _choice(row["status"], _RESULTS),
                "modelCount": count,
                "catalogUpdated": _flag(row.get("catalogUpdated", False)),
            }
        except (ValueError, TypeError, KeyError, AttributeError):
            raise NativeSettingsError("invalid_response") from None
