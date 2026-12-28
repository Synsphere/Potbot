"""Explicit managed-broker opt-in and honest read-only service readiness.

Current native Ollama exposes a raw loopback API, not an exclusive manager-owned
private transport. Do not activate automatic placement merely because a signed
process, floor catalogue or enough VRAM exists. Strict opt-in blocks raw local
worker execution until a registered, independently qualified private backend is
available; the ordinary non-opted-in configuration is unchanged.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import DomainError, InvalidInputError, ScopeDeniedError
from potbot.models.placement_authority import FloorCatalogue
from potbot.models.placement_resources import NvidiaPin

REQUIRED_ENV = "POTBOT_MANAGED_PLACEMENT_REQUIRED"
CONFIG = ".potbot/managed-placement.json"
_MAX = 65536


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in items:
        if key in result:
            raise InvalidInputError("Duplicate managed placement configuration field")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class RuntimeStatus:
    configured: bool
    required: bool
    state: str
    reason: str | None
    backend: str | None = None
    floor_catalogue: Path | None = None
    nvidia: NvidiaPin | None = None

    def view(self) -> dict[str, Any]:
        return {
            "configured": self.configured,
            "required": self.required,
            "state": self.state,
            "reason": self.reason,
            "backend": self.backend,
            "exclusive_custody": False,
            "automatic_loading_enabled": False,
            "raw_local_generation_allowed": not self.required,
        }


def status(project: Path | None = None) -> RuntimeStatus:
    """No process launch, network access, private key inspection or file writes."""
    if project is None:
        from potbot.dependencies import project_root

        project = project_root()
    path = project / CONFIG
    required_env = os.environ.get(REQUIRED_ENV) == "1"
    try:
        try:
            path.stat()
            present = True
        except FileNotFoundError:
            present = False
        if not present:
            if required_env:
                return RuntimeStatus(False, True, "blocked", "managed_configuration_missing")
            return RuntimeStatus(False, False, "disabled", "not_opted_in")
        if (
            path.is_symlink()
            or path.resolve(strict=True).parent != (project / ".potbot").resolve(strict=True)
            or not path.is_file()
        ):
            raise InvalidInputError("Invalid managed placement configuration path")
        with path.open("rb") as source:
            raw = source.read(_MAX + 1)
        if len(raw) > _MAX:
            raise InvalidInputError("Oversized managed placement configuration")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if (
            type(doc) is not dict
            or set(doc) != {"schema_version", "enabled", "backend", "floor_catalogue", "nvidia"}
            or type(doc["schema_version"]) is not int
            or doc["schema_version"] != 1
            or type(doc["enabled"]) is not bool
            or doc["backend"] not in ("native_loopback", "private_stdio_v1")
        ):
            raise InvalidInputError("Invalid managed placement configuration")
        if not doc["enabled"] and not required_env:
            return RuntimeStatus(True, False, "disabled", "not_opted_in", doc["backend"])
        floors = Path(doc["floor_catalogue"])
        if not floors.is_absolute() or floors.resolve(strict=True) != floors:
            raise InvalidInputError("Invalid managed floor catalogue path")
        FloorCatalogue.read(floors)
        nvidia = None
        raw_gpu = doc["nvidia"]
        if raw_gpu is not None:
            if type(raw_gpu) is not dict or set(raw_gpu) != {"binary", "binary_sha256", "gpu_uuid"}:
                raise InvalidInputError("Invalid managed NVIDIA observation pin")
            nvidia = NvidiaPin(
                Path(raw_gpu["binary"]), raw_gpu["binary_sha256"], raw_gpu["gpu_uuid"]
            )
        reason = (
            "backend_isolation_unproven"
            if doc["backend"] == "native_loopback"
            else "private_runtime_unregistered_or_unqualified"
        )
        return RuntimeStatus(True, True, "blocked", reason, doc["backend"], floors, nvidia)
    except (DomainError, OSError, ValueError, KeyError, TypeError, RecursionError):
        # A present malformed opt-in cannot silently bypass the requested mode.
        return RuntimeStatus(True, True, "blocked", "invalid_managed_placement_configuration")


def strict_required(project: Path | None = None) -> bool:
    return os.environ.get(REQUIRED_ENV) == "1" or status(project).required


def require_raw_local_allowed(project: Path | None = None) -> None:
    if strict_required(project):
        raise ScopeDeniedError("Managed placement is required; raw local model execution is held")


def readiness(project: Path | None = None) -> dict[str, Any]:
    """Actual signed owner registry and broker state, metadata-only.

    Reading status must not instantiate a model runner or create a ledger.
    """
    result = status(project)
    view = result.view()
    if not result.required:
        return view
    try:
        from potbot.instance import runtime_home
        from potbot.models.ollama_runner import LocalOllamaRunner
        from potbot.models.owner_bound_transport import WindowsOwnerTransport
        from potbot.models.owner_pin_registry import OwnerResolver
        from potbot.models.placement_broker import ManagerOwnedBroker, ReadOnlyNativeBackend

        resolver = OwnerResolver.from_environment()
        if resolver is None:
            view["owner_publication"] = "unavailable"
            return view
        ledger = (runtime_home() / "placement-ledger.sqlite").resolve()
        broker = ManagerOwnedBroker(ledger, ReadOnlyNativeBackend(WindowsOwnerTransport(resolver)))
        runners = []
        for port in sorted(resolver.public):
            for device in ("cpu", "gpu"):
                runner = LocalOllamaRunner(port, device)
                if resolver(runner) is not None:
                    runners.append({"port": port, "device": device, **broker.status(runner)})
                    break
        view["owner_publication"] = "reader_registered"
        view["runners"] = runners
    except (DomainError, ImportError, OSError, ValueError, KeyError, TypeError):
        view["owner_publication"] = "unavailable"
    return view
