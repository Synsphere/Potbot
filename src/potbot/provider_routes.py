"""Installed FlowProviders routes and bounded, public operator configuration.

Catalogue membership describes an available route, not permission to disclose
prompts, spend money, run a tool, or use a model for reasoning. Secrets remain
separate from these public options in the existing native credential vault.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

from flowproviders import access_routes, get_provider, list_providers
from flowproviders.configuration import ConfigurationVariable, configuration_schema
from flowproviders.universal_transport import checked_url, provider_root

from potbot.domain.errors import CapabilityUnavailableError, DomainError, InvalidInputError
from potbot.models.compatible_services import CompatibleService
from potbot.models.providers import PROVIDERS
from potbot.tools.secrets import CaptureRedactor

MAX_OPTIONS_BYTES = 4096


def validate_public_secrecy(options: Mapping[str, str], secrets: tuple[str, ...]) -> None:
    """Credentials belong only in secret fields, including common encoded forms."""
    redactor = CaptureRedactor(secrets)
    for value in options.values():
        for _ in range(3):
            raw = value.encode()
            if redactor.redact_bytes(raw) != raw:
                raise InvalidInputError("Public provider options must not contain credentials.")
            value = unquote(value)


def option_account(provider: str) -> str:
    """Only a canonical installed route with public fields owns an options slot."""
    spec = get_provider(provider)
    if spec.id != provider or not any(not field.secret for field in configuration_schema(provider)):
        raise InvalidInputError("This provider has no stored public configuration.")
    return "provider_options." + provider


def validate_options(provider: str, values: object, *, required: bool = False) -> dict[str, str]:
    """Validate every field before any vault write; never reflect rejected values."""
    fields = {field.name: field for field in configuration_schema(provider) if not field.secret}
    if not isinstance(values, Mapping) or set(values) - fields.keys():
        raise InvalidInputError("Unsupported public provider configuration fields.")
    result: dict[str, str] = {}
    for name, value in values.items():
        field = fields[name]
        if (
            not isinstance(value, str)
            or len(value) > 2048
            or any(not 32 <= ord(char) <= 126 for char in value)
        ):
            raise InvalidInputError("Provider configuration must contain bounded public strings.")
        if not value:
            continue
        if field.kind == "url":
            checked_url(value, loopback=True)
        if field.kind == "choice" and value not in field.choices:
            raise InvalidInputError("Unsupported provider configuration choice.")
        # Options used in HTTP headers and path templates must not inject syntax.
        if name in {"account_id", "client_id"} and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise InvalidInputError("Invalid provider account or client identifier.")
        if name == "api_name" and not re.fullmatch(r"/?[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}", value):
            raise InvalidInputError("Use the named Gradio API endpoint from its View API page.")
        result[name] = value
    for name, field in fields.items():
        if name not in result and field.default is not None:
            result[name] = field.default
        if required and field.required and not result.get(name):
            raise InvalidInputError("Complete all required public provider configuration fields.")
    if len(json.dumps(result, separators=(",", ":")).encode()) > MAX_OPTIONS_BYTES:
        raise InvalidInputError("Public provider configuration exceeds its storage allowance.")
    return result


def load_options(provider: str, store: Any) -> dict[str, str]:
    """Return validated public fields only, including after a service restart."""
    fields = tuple(field for field in configuration_schema(provider) if not field.secret)
    if not fields:
        return {}
    raw = store.get(option_account(provider))
    if raw is None:
        return validate_options(provider, {})
    try:
        if len(raw.encode()) > MAX_OPTIONS_BYTES:
            raise ValueError
        value = json.loads(raw)
        return validate_options(provider, value)
    except (DomainError, ValueError, TypeError, AttributeError, RecursionError):
        raise InvalidInputError("Stored provider configuration is invalid.") from None


class ProviderRoutes:
    """Exact installed catalogue plus explicitly admitted compatible services."""

    def __init__(self, compatible_services: tuple[CompatibleService, ...] = ()) -> None:
        self.specs = {spec.id: spec for spec in list_providers()}
        self.compatible = {service.id: service for service in compatible_services}
        self.ids = tuple(sorted((*self.specs, *self.compatible)))
        self.offers: dict[str, list[dict[str, str]]] = {provider: [] for provider in self.specs}
        for route in access_routes():
            provider = route["provider_id"]
            if provider not in self.offers:
                raise CapabilityUnavailableError(
                    "The installed provider route catalogue is inconsistent."
                )
            self.offers[provider].append(
                {
                    "id": route["route_id"],
                    "label": route["provider"],
                    "access": route["catalog_access"],
                    "entitlement": route["allowance"],
                    "constraints": route["constraints"],
                    "link": route["access_url"],
                }
            )

    def provider(self, provider: str) -> str:
        if provider not in self.ids:
            raise InvalidInputError("Unsupported provider route.")
        return provider

    def fields(self, provider: str) -> tuple[ConfigurationVariable, ...]:
        return configuration_schema(self.provider(provider))

    def options(self, provider: str, store: Any) -> dict[str, str]:
        self.provider(provider)
        if provider in self.compatible:
            service = self.compatible[provider]
            return {"base_url": service.base_url, "output_limit_field": service.output_limit_field}
        return load_options(provider, store)

    def metadata(self, provider: str) -> dict[str, Any]:
        fields = self.fields(provider)
        secret = next((field for field in fields if field.secret), None)
        spec = self.specs.get(provider)
        access_token = bool(
            secret and secret.environment_variable and secret.environment_variable.endswith("TOKEN")
        )
        auth_type = (
            "none"
            if secret is None
            else "access_token"
            if access_token and secret.required
            else "optional"
            if not secret.required
            else "api_key"
        )
        return {
            "id": provider,
            "label": spec.label if spec else provider,
            "access": spec.access if spec else "api",
            "adapter": spec.adapter if spec else "openai_compatible",
            "operations": list(spec.operations) if spec else ["chat"],
            "docsUrl": spec.docs_url if spec else None,
            "notes": spec.notes
            if spec
            else "API destination is managed by the operator's hosted policy.",
            "authType": auth_type,
            "credentialLabel": "OAuth access token"
            if spec and spec.adapter == "mcp"
            else "Access token"
            if access_token
            else "API key",
            "configurationSchema": [field.to_dict() for field in fields],
            "environmentVariable": secret.environment_variable if secret else None,
            "routes": self.offers.get(provider, []),
            "modelDiscoverySupported": provider in PROVIDERS
            or provider in self.compatible
            or bool(spec and (spec.catalog_path or spec.adapter == "ollama")),
            "reasoningSupported": provider in PROVIDERS or provider in self.compatible,
        }

    def validated_options(self, provider: str, values: object) -> dict[str, str]:
        self.provider(provider)
        result = validate_options(provider, values, required=True)
        if provider in self.compatible:
            if result != self.options(provider, None):
                raise InvalidInputError("Compatible destinations are managed by the hosted policy.")
        elif self.specs[provider].required_options:
            provider_root(self.specs[provider], result)
        return result
