"""Cold GPU evidence and physical placement prerequisites, never live routes.

This deliberately performs no model loading or inference. The separate admission
coordinator must serialize all participating workloads, prove listener ownership,
collect a fresh physical snapshot and hold its reservation through placement.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import ModelRequirement
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_discovery import local_candidates, local_inventory
from potbot.evaluation.routing_native_receipts import NativeQuality, load_native_quality
from potbot.models.ollama_managed import verified_runner

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext
    from potbot.evaluation.routing_evidence import Candidate, Settings
    from potbot.models.hosted_policy import HostedPolicy


@dataclass(frozen=True, slots=True)
class ColdNativeEvidence:
    """The exact role/level receipt is valid; no live residency is implied."""

    model: Candidate
    role: str
    level: str
    quality: NativeQuality
    policy_fingerprint: str
    validated_monotonic: float


def inspect_cold_native(
    project: Path,
    policy_path: Path,
    policy: HostedPolicy,
    settings: Settings,
    context: WorkspaceContext,
    name: str,
    role: str,
    level: str,
    listener_owned: Callable[[int], bool],
) -> ColdNativeEvidence | None:
    """Read pinned local inventory and native evidence for one explicit role.

    Call this only on an independently verified, operator-owned listener. The
    managed profile authenticates the intended binary and store on disk; it does
    not authenticate a currently bound socket. The returned value must never be
    added to Discovery.scan() or passed to the generation provider as a route.
    """
    requirement = ModelRequirement(role, level)
    if requirement.difficulty == "auto" or not settings.specialized_routing:
        raise InvalidInputError("Cold evidence requires an explicit specialist level")
    rule = policy.rule("ollama", name, role)
    runner = rule.ollama_runner
    generation = rule.ollama_generation
    if (
        runner is None
        or runner.device != "gpu"
        or generation is None
        or generation.gpu_layers is None
        or generation.minimum_vram_fraction is None
        or rule.input_microunits_per_million
        or rule.output_microunits_per_million
    ):
        return None
    if policy.read(policy_path).fingerprint != policy.fingerprint:
        return None
    verified = verified_runner(project, policy_path, runner.port)
    if verified.runner != runner or listener_owned(runner.port) is not True:
        return None
    matches = [
        item
        for item in local_candidates(local_inventory(runner=runner), policy, runner=runner)
        if item.name == name and item.revision == rule.ollama_manifest_sha256 and item.granted
    ]
    if len(matches) != 1 or local_inventory(resident=True, runner=runner):
        return None
    candidate = matches[0]
    accepted, _ = load_native_quality(
        policy_path.with_name("native-quality"), context, [candidate], settings, policy
    )
    quality = accepted.get((candidate, role, requirement.difficulty))
    if quality is None or not quality.current():
        return None
    if (
        policy.read(policy_path).fingerprint != policy.fingerprint
        or listener_owned(runner.port) is not True
    ):
        return None
    return ColdNativeEvidence(
        candidate, role, requirement.difficulty, quality, policy.fingerprint, time.monotonic()
    )


@dataclass(frozen=True, slots=True)
class ColdFloors:
    """Operator-established cold start limits, pinned to the generation profile."""

    model: str
    manifest_sha256: str
    generation_sha256: str
    available_ram_mib: int
    free_vram_mib: int

    def matches(self, evidence: ColdNativeEvidence, policy: HostedPolicy) -> bool:
        generation = policy.local_generation(evidence.model.name)
        return (
            generation is not None
            and self.model == evidence.model.name
            and self.manifest_sha256 == evidence.model.revision
            and self.generation_sha256 == content_hash(generation.to_dict())
            and type(self.available_ram_mib) is int
            and type(self.free_vram_mib) is int
            and self.available_ram_mib >= 1024
            and self.free_vram_mib >= 1024
        )


@dataclass(frozen=True, slots=True)
class ColdPhysicalSnapshot:
    """Independent host observations. None means unknown, never available."""

    observed_monotonic: float
    available_ram_mib: int | None
    free_vram_mib: int | None
    exclusive_reservation: bool
    listener_owned: bool
    all_gpu_runners_empty: bool
    competing_gpu_load_absent: bool


def cold_hold(
    evidence: ColdNativeEvidence,
    floors: ColdFloors,
    policy: HostedPolicy,
    snapshot: ColdPhysicalSnapshot,
) -> str | None:
    """Pure, fail-closed gate. None is not proof of a successful placement."""
    if evidence.policy_fingerprint != policy.fingerprint or not floors.matches(evidence, policy):
        return "gpu_cold_floors_unpinned"
    if not 0 <= time.monotonic() - snapshot.observed_monotonic <= 2:
        return "gpu_physical_snapshot_stale"
    if snapshot.exclusive_reservation is not True:
        return "gpu_reservation_required"
    if snapshot.listener_owned is not True:
        return "gpu_listener_unverified"
    if snapshot.all_gpu_runners_empty is not True or snapshot.competing_gpu_load_absent is not True:
        return "gpu_occupancy_unknown_or_busy"
    if (
        type(snapshot.available_ram_mib) is not int
        or snapshot.available_ram_mib < floors.available_ram_mib
    ):
        return "gpu_cold_ram_floor"
    if type(snapshot.free_vram_mib) is not int or snapshot.free_vram_mib < floors.free_vram_mib:
        return "gpu_cold_vram_floor"
    if (
        evidence.quality.expires_at <= time.time()
        or not 0 <= time.monotonic() - evidence.validated_monotonic <= 30
    ):
        return "gpu_cold_qualification_changed"
    return None
