"""Passive FlowProviders MCP profiles, independent of admitted installations.

Reading this catalogue never opens a server, resolves a credential, registers an
OAuth client or creates an installed binding. The shared provider setup owner
stores credentials; existing MCP admission and execution owners retain control
over live server observations and calls.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from flowproviders.catalog import list_providers
from flowproviders.configuration import configuration_schema

from potbot.domain.errors import CapabilityUnavailableError

MAX_AVAILABLE_MCP_PROVIDERS = 512
MAX_AVAILABLE_MCP_BYTES = 1_048_576


def _public_https(value: str | None) -> str:
    """Only public catalogue URLs, with no credential or query payload."""
    try:
        parsed = urlsplit(value or "")
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 2048
            or any(char.isspace() or ord(char) < 32 for char in value)
            or "\\" in value
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        return value
    except ValueError:
        raise CapabilityUnavailableError("The MCP provider catalogue has an invalid URL") from None


def available_mcp_providers() -> list[dict[str, Any]]:
    """Discover every installed FlowProviders MCP profile without provider I/O."""
    providers = sorted(
        (spec for spec in list_providers() if spec.adapter == "mcp"),
        key=lambda spec: spec.id,
    )
    if len(providers) > MAX_AVAILABLE_MCP_PROVIDERS:
        raise CapabilityUnavailableError("The MCP provider catalogue exceeds its display bound")
    result = [
        {
            "id": spec.id,
            "name": spec.label,
            "source": "flowproviders",
            "transport": "streamable_http",
            "endpoint": _public_https(spec.base_url),
            "docsUrl": _public_https(spec.docs_url) if spec.docs_url else None,
            "notes": spec.notes,
            "configurationSchema": [field.to_dict() for field in configuration_schema(spec.id)],
            "executable": False,
        }
        for spec in providers
    ]
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_AVAILABLE_MCP_BYTES:
        raise CapabilityUnavailableError("The MCP provider catalogue exceeds its display bound")
    return result
