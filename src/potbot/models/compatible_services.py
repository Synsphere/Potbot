"""Operator-owned identities and API roots for OpenAI-compatible services."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from potbot.domain.errors import InvalidInputError

MAX_COMPATIBLE_SERVICES = 16
_PROVIDER = re.compile(r"compatible-[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z", re.ASCII)
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_PATH = re.compile(r"(?:/[A-Za-z0-9_~-][A-Za-z0-9_.~-]*)*/?\Z", re.ASCII)


def is_compatible_provider(value: object) -> bool:
    return isinstance(value, str) and len(value) <= 48 and _PROVIDER.fullmatch(value) is not None


def compatible_credential_variable(provider: str) -> str:
    if not is_compatible_provider(provider):
        raise InvalidInputError("Unknown OpenAI-compatible service identity.")
    return "POTBOT_" + provider.upper().replace("-", "_") + "_API_KEY"


def compatible_api_root(value: object) -> str:
    """Accept only an explicit HTTPS API root, or HTTP on literal loopback."""
    try:
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 512
            or any(not 33 <= ord(char) <= 126 or char in "\\?#" for char in value)
        ):
            raise ValueError
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
        if parts.username is not None or parts.password is not None or port == 0:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
            if len(host) > 253 or not all(_HOST.fullmatch(label) for label in host.split(".")):
                raise ValueError from None
        if parts.scheme != "https" and not (
            parts.scheme == "http" and host in {"127.0.0.1", "::1"}
        ):
            raise ValueError
        authority = f"[{address}]" if isinstance(address, ipaddress.IPv6Address) else host
        if parts.netloc.lower() != authority + (f":{port}" if port is not None else ""):
            raise ValueError
        if not _PATH.fullmatch(parts.path):
            raise ValueError
        return (
            f"{parts.scheme}://{authority}" + (f":{port}" if port else "") + parts.path.rstrip("/")
        )
    except ValueError:
        raise InvalidInputError(
            "Compatible API roots require HTTPS (or literal loopback HTTP), without credentials, queries or fragments."
        ) from None


@dataclass(frozen=True, slots=True)
class CompatibleService:
    id: str
    base_url: str
    output_limit_field: str = "max_tokens"

    def __post_init__(self) -> None:
        if not is_compatible_provider(self.id) or self.output_limit_field not in (
            "max_tokens",
            "max_completion_tokens",
        ):
            raise InvalidInputError(
                "Invalid OpenAI-compatible service identity or output limit field."
            )
        object.__setattr__(self, "base_url", compatible_api_root(self.base_url))

    @classmethod
    def from_dict(cls, value: object) -> CompatibleService:
        if (
            not isinstance(value, dict)
            or not {"id", "base_url"} <= value.keys()
            or set(value) - {"id", "base_url", "output_limit_field"}
        ):
            raise InvalidInputError("Invalid OpenAI-compatible service configuration.")
        return cls(value["id"], value["base_url"], value.get("output_limit_field", "max_tokens"))

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "base_url": self.base_url,
            "output_limit_field": self.output_limit_field,
        }
