"""Load optional native Syn SDK modules from the installed runtime environment."""

from importlib import import_module
from typing import Any

from potbot.domain.errors import CapabilityUnavailableError


def native_client(module: str) -> Any:
    if module not in {"native_host", "pubsub", "remote_rpc", "relay_status", "operator_protocol"}:
        raise ValueError("Unknown native Syn client module")
    try:
        return import_module("syn_client." + module)
    except ImportError:
        raise CapabilityUnavailableError(
            "The installed Syn client lacks the selected native workspace API"
        ) from None
