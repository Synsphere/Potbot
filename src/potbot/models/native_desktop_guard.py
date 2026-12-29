"""Production-only desktop coexistence, never a benchmark admission exception.

Only a host-injected authenticated resolver may acknowledge one exact
supervisor-owned loopback frontend listener on port 3100. No model process, GPU activity or other listener is ignored. Conservative
RAM/VRAM floors are omitted only for the explicitly selected exact Dragon
Qwen profile; hard checks are unchanged.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation import publisher_resident_guard as guard
from potbot.evaluation.agentic_qualification_policy import require

FrontendResolver = Callable[[guard.Listener], bool]
_FRONTEND_PORT = 3100
DRAGON_QWEN_PROFILE_SHA256 = "73b62d70057fe7aec7a8566a5343cddf4ea3ad97431a06eb0b525504319469e8"
DRAGON_QWEN_POLICY = "qwen-dragon-memory-pressure"


@dataclass(frozen=True, slots=True)
class DragonQwenMemoryAllowance:
    profile_sha256: str


def dragon_qwen_allowance(
    profile: dict[str, Any],
    enabled: bool,
    resolver: FrontendResolver | None,
) -> DragonQwenMemoryAllowance | None:
    require(type(enabled) is bool, "Invalid Dragon Qwen memory setting")
    if not enabled:
        return None
    allowance = DragonQwenMemoryAllowance(content_hash(profile))
    _resource_policy(allowance, resolver)
    return allowance


def _resource_policy(
    allowance: DragonQwenMemoryAllowance | None,
    resolver: FrontendResolver | None,
) -> str | None:
    if allowance is None:
        return None
    require(
        type(allowance) is DragonQwenMemoryAllowance
        and allowance.profile_sha256 == DRAGON_QWEN_PROFILE_SHA256
        and sys.platform == "win32"
        and socket.gethostname().casefold() == "dragon"
        and resolver is not None,
        "Memory pressure allowance is limited to exact creator Qwen on the Dragon desktop",
    )
    # Reuse only the existing actual-observation predicate, not its formal
    # continuation authority. All other checks including exact device remain.
    return guard.SEGMENT_RESOURCE_POLICY


def resource_snapshot(observation: guard.HostObservation) -> dict[str, int | float]:
    # Retain only actual measured scalar resource facts, not other process data.
    return {
        "ram_available_bytes": observation.ram_available_bytes,
        "gpu_free_mib": observation.gpu_free_mib,
        "gpu_temp_c": observation.gpu_temp_c,
        "gpu_util_percent": observation.gpu_util_percent,
        "c_available_bytes": observation.c_available_bytes,
        "z_available_bytes": observation.z_available_bytes,
    }


def _projection(
    observation: guard.HostObservation, resolver: FrontendResolver
) -> guard.HostObservation:
    """Project only one authenticated frontend out of the listener guard.

    The actual observation is unchanged and is returned to callers for
    telemetry/device proofs. Duplicate/wildcard/foreign frontend remains
    unfiltered; no model PID or compute inventory is ever projected.
    """
    listeners = [x for x in observation.listeners if x.port == _FRONTEND_PORT]
    if not listeners:
        return observation
    require(len(listeners) == 1, "Desktop frontend listener is ambiguous")
    sibling = listeners[0]
    require(
        sibling.host == "127.0.0.1" and type(sibling.pid) is int and sibling.pid > 0,
        "Desktop frontend is not exact IPv4 loopback owner",
    )
    require(
        sibling.pid not in observation.model_process_pids,
        "Desktop frontend is an observed model process",
    )
    # A resolver is injected only by trusted host assembly. Any missing or
    # mismatching signed process/socket/epoch proof fails closed.
    require(resolver(sibling) is True, "Desktop frontend ownership proof unavailable")
    return replace(observation, listeners=tuple(x for x in observation.listeners if x != sibling))


def cold_admission(
    *,
    frontend_resolver: FrontendResolver | None = None,
    memory_allowance: DragonQwenMemoryAllowance | None = None,
) -> guard.HostObservation:
    policy = _resource_policy(memory_allowance, frontend_resolver)
    if frontend_resolver is None:
        return guard.cold_admission()
    actual = guard.observe_host()
    guard.require_admission(_projection(actual, frontend_resolver), resource_policy=policy)
    return actual


def resident_admission(
    owner: guard.Owner,
    baseline_compute_pids: frozenset[int],
    *,
    frontend_resolver: FrontendResolver | None = None,
    memory_allowance: DragonQwenMemoryAllowance | None = None,
) -> guard.HostObservation:
    policy = _resource_policy(memory_allowance, frontend_resolver)
    if frontend_resolver is None:
        return guard.resident_admission(owner, baseline_compute_pids)
    owner.verify()
    actual = guard.observe_host()
    guard.require_admission(
        _projection(actual, frontend_resolver),
        owner_pid=owner.pid,
        baseline_compute_pids=baseline_compute_pids,
        resource_policy=policy,
    )
    owner.verify()
    return actual
