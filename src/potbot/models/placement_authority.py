"""Exact managed-owner, native qualification and physical placement authority.

Assembly is explicit. Idle/workload and replaced-process-tree proofs are
required independently; signed identity and empty inventory do not imply an
absence of queued or uncertain generation work.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_discovery import local_candidates
from potbot.evaluation.routing_evidence import Settings
from potbot.evaluation.routing_native_receipts import load_native_quality
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models import ollama_service
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.ollama_managed import _publication_inputs, verified_runner
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import OwnerPin
from potbot.models.placement_coordinator import OwnerTransport, PhysicalObservation, PlacementSpec

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext

_SHA = re.compile(r"[a-f0-9]{64}")
_MAX = 65536


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in items:
        if key in values:
            raise InvalidInputError("Duplicate placement floor field")
        values[key] = value
    return values


@dataclass(frozen=True, slots=True)
class FloorGrant:
    runner: LocalOllamaRunner
    model: str
    manifest_sha256: str
    generation_sha256: str
    ram_floor_mib: int
    vram_floor_mib: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.model, str)
            or not self.model
            or not _SHA.fullmatch(self.manifest_sha256)
            or not _SHA.fullmatch(self.generation_sha256)
            or type(self.ram_floor_mib) is not int
            or not 1024 <= self.ram_floor_mib <= 2**30
            or type(self.vram_floor_mib) is not int
            or (self.runner.device == "cpu" and self.vram_floor_mib != 0)
            or (self.runner.device == "gpu" and not 1024 <= self.vram_floor_mib <= 2**30)
        ):
            raise InvalidInputError("Invalid placement floor grant")

    def matches(self, spec: PlacementSpec) -> bool:
        return (
            self.runner == spec.runner
            and self.model == spec.model
            and self.manifest_sha256 == spec.manifest
            and self.generation_sha256 == content_hash(spec.profile.to_dict())
            and self.ram_floor_mib == spec.ram_floor_mib
            and self.vram_floor_mib == spec.vram_floor_mib
        )


@dataclass(frozen=True, slots=True)
class FloorCatalogue:
    entries: tuple[FloorGrant, ...]

    @classmethod
    def read(cls, path: Path) -> FloorCatalogue:
        if path.is_symlink() or path.resolve(strict=True) != path or not path.is_file():
            raise InvalidInputError("Unverified placement floor file")
        with path.open("rb") as stream:
            raw = stream.read(_MAX + 1)
        if len(raw) > _MAX:
            raise InvalidInputError("Oversized placement floor catalogue")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if (
            type(doc) is not dict
            or set(doc) != {"schema_version", "entries"}
            or type(doc["schema_version"]) is not int
            or doc["schema_version"] != 1
        ):
            raise InvalidInputError("Invalid placement floor schema")
        rows = doc["entries"]
        if type(rows) is not list or not 1 <= len(rows) <= 128:
            raise InvalidInputError("Invalid placement floor entries")
        grants = []
        seen = set()
        for row in rows:
            if type(row) is not dict or set(row) != {
                "runner",
                "model",
                "manifest_sha256",
                "generation_sha256",
                "ram_floor_mib",
                "vram_floor_mib",
            }:
                raise InvalidInputError("Invalid placement floor entry")
            grant = FloorGrant(
                LocalOllamaRunner.from_dict(row["runner"]),
                row["model"],
                row["manifest_sha256"],
                row["generation_sha256"],
                row["ram_floor_mib"],
                row["vram_floor_mib"],
            )
            key = (grant.runner, grant.model, grant.manifest_sha256, grant.generation_sha256)
            if key in seen:
                raise InvalidInputError("Duplicate placement floor identity")
            seen.add(key)
            grants.append(grant)
        return cls(tuple(grants))


class PhysicalProvider(Protocol):
    def __call__(self, spec: PlacementSpec, *, cold: bool) -> PhysicalObservation: ...


class ManagedAuthority:
    """No defaults for workload idle, physical accounting or old owner teardown."""

    def __init__(
        self,
        project: Path,
        provider_policy: Path,
        settings: Path,
        floors: Path,
        context: WorkspaceContext,
        resolver: Callable[[LocalOllamaRunner], OwnerPin | None],
        transport: OwnerTransport,
        physical: PhysicalProvider,
        runner_idle: Callable[[LocalOllamaRunner, str], bool],
        owner_gone: Callable[[LocalOllamaRunner, str], bool],
    ):
        self.project, self.provider_policy, self.settings, self.floors = (
            project,
            provider_policy,
            settings,
            floors,
        )
        self.context = context
        self.resolver, self.transport, self.physical_provider = resolver, transport, physical
        self.idle_proof, self.gone_proof = runner_idle, owner_gone

    def owner(self, runner: LocalOllamaRunner) -> str | None:
        pin = self.resolver(runner)
        return pin.identity if pin is not None and pin.runner == runner else None

    def runner_idle(self, runner: LocalOllamaRunner, owner: str) -> bool:
        return self.owner(runner) == owner and self.idle_proof(runner, owner) is True

    def owner_gone(self, runner: LocalOllamaRunner, previous_owner: str) -> bool:
        return self.gone_proof(runner, previous_owner) is True

    def physical(self, spec: PlacementSpec, *, cold: bool) -> PhysicalObservation:
        return self.physical_provider(spec, cold=cold)

    def spec_for(self, model: str, role: str, level: str) -> PlacementSpec | None:
        """Create a floor-pinned specification, not qualified or resident yet."""
        try:
            policy = HostedPolicy.read(self.provider_policy)
            rule = policy.rule("ollama", model, role)
            if (
                rule.ollama_runner is None
                or rule.ollama_manifest_sha256 is None
                or rule.ollama_generation is None
            ):
                return None
            for floor in FloorCatalogue.read(self.floors).entries:
                if (
                    floor.model == model
                    and floor.runner == rule.ollama_runner
                    and floor.manifest_sha256 == rule.ollama_manifest_sha256
                    and floor.generation_sha256 == content_hash(rule.ollama_generation.to_dict())
                ):
                    return PlacementSpec(
                        rule.ollama_runner,
                        model,
                        rule.ollama_manifest_sha256,
                        rule.ollama_generation,
                        role,
                        level,
                        floor.ram_floor_mib,
                        floor.vram_floor_mib,
                    )
        except (DomainError, OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        return None

    def permitted(self, spec: PlacementSpec) -> bool:
        """Regrade native exact-role evidence, using only owner-bound inventory/version reads."""
        try:
            policy = HostedPolicy.read(self.provider_policy)
            settings = Settings.read(self.settings)
            floors = FloorCatalogue.read(self.floors)
            rule = policy.rule("ollama", spec.model, spec.role)
            if (
                not settings.enabled
                or not settings.specialized_routing
                or not settings.native_quality_trust
                or rule.ollama_runner != spec.runner
                or rule.ollama_manifest_sha256 != spec.manifest
                or rule.ollama_generation != spec.profile
                or rule.input_microunits_per_million
                or rule.output_microunits_per_million
                or not any(floor.matches(spec) for floor in floors.entries)
            ):
                return False
            pin = self.resolver(spec.runner)
            if pin is None or pin.runner != spec.runner:
                return False
            verified = verified_runner(self.project, self.provider_policy, spec.runner.port)
            profile_sha, models = _publication_inputs(self.project, self.provider_policy, verified)
            if (
                verified.runner != spec.runner
                or pin.store_profile_sha256 != profile_sha
                or pin.models != models
                or pin.binary != verified.binary
                or pin.binary_sha256 != ollama_service.BINARY_SHA256
            ):
                return False

            def read(path: str, maximum: int) -> dict[str, Any]:
                return self.transport.request(
                    spec.runner,
                    pin.identity,
                    "GET",
                    path,
                    data=None,
                    deadline=time.monotonic() + 5,
                    maximum=maximum,
                )

            def version(origin: str) -> str:
                if origin != spec.runner.origin:
                    raise ProbeDeferred("placement_version_origin_mismatch")
                value = read("/api/version", 4096).get("version")
                if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
                    raise ProbeDeferred("placement_version_unverified")
                return value

            rows = read("/api/tags", 256 * 1024).get("models")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                return False
            candidates = [
                item
                for item in local_candidates(rows, policy, runner=spec.runner)
                if item.name == spec.model and item.revision == spec.manifest and item.granted
            ]
            if len(candidates) != 1:
                return False
            accepted, _ = load_native_quality(
                self.provider_policy.with_name("native-quality"),
                self.context,
                candidates,
                settings,
                policy,
                version_observer=version,
            )
            evidence = accepted.get((candidates[0], spec.role, spec.level))
            return (
                evidence is not None
                and evidence.current()
                and self.resolver(spec.runner) == pin
                and HostedPolicy.read(self.provider_policy).fingerprint == policy.fingerprint
                and Settings.read(self.settings) == settings
                and FloorCatalogue.read(self.floors) == floors
            )
        except (DomainError, OSError, ValueError, KeyError, TypeError, RecursionError, ImportError):
            return False
