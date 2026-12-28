"""Fresh host RAM/NVIDIA telemetry for cooperative placement admission.

GPU memory telemetry cannot prove exclusive workload admission. The caller must
also establish a fresh independent allocation/custody observation. Unknown or
unsupported process data is a hold; no GPU process is killed or evicted.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.routing_resources import MIB, ProbeDeferred, available_ram_bytes
from potbot.models.owner_bound_transport import _digest
from potbot.models.placement_coordinator import PhysicalObservation, PlacementSpec

_SHA = re.compile(r"[a-f0-9]{64}")
_UINT = re.compile(r"[0-9]{1,10}")


@dataclass(frozen=True, slots=True)
class NvidiaPin:
    binary: Path
    binary_sha256: str
    gpu_uuid: str

    def __post_init__(self) -> None:
        if not self.binary.is_absolute() or not _SHA.fullmatch(self.binary_sha256):
            raise InvalidInputError("Invalid pinned NVIDIA telemetry binary")
        try:
            parsed = UUID(self.gpu_uuid.removeprefix("GPU-"))
        except (ValueError, AttributeError):
            raise InvalidInputError("Invalid pinned NVIDIA device UUID") from None
        if self.gpu_uuid != "GPU-" + str(parsed):
            raise InvalidInputError("NVIDIA UUID must use canonical GPU- form")


@dataclass(frozen=True, slots=True)
class NvidiaObservation:
    observed: float
    uuid: str
    total_mib: int
    free_mib: int
    compute_pids: frozenset[int]


@dataclass(frozen=True, slots=True)
class AllocationProof:
    """Independent cooperative ledger, process-tree and workload custody proof."""

    observed: float
    all_allocations_accounted: bool
    gpu_exclusive: bool
    permitted_compute_pids: frozenset[int] | None


def _number(raw: str) -> int:
    if not _UINT.fullmatch(raw):
        raise ProbeDeferred("placement_nvidia_unknown")
    return int(raw)


def _rows(raw: str) -> list[list[str]]:
    if len(raw) > 65536:
        raise ProbeDeferred("placement_nvidia_output_limit")
    return [[field.strip() for field in row.split(",")] for row in raw.splitlines() if row.strip()]


def parse_nvidia(pin: NvidiaPin, memory: str, processes: str, observed: float) -> NvidiaObservation:
    """Each query is exact-device scoped; stale, malformed or unknown is unsafe."""
    rows = _rows(memory)
    if len(rows) != 1 or len(rows[0]) != 3 or rows[0][0] != pin.gpu_uuid:
        raise ProbeDeferred("placement_nvidia_device_mismatch")
    total, free = _number(rows[0][1]), _number(rows[0][2])
    if not 0 < total <= 2**30 or not 0 <= free <= total:
        raise ProbeDeferred("placement_nvidia_memory_invalid")
    pids = set()
    for row in _rows(processes):
        if len(row) != 2 or row[0] != pin.gpu_uuid:
            raise ProbeDeferred("placement_nvidia_process_unknown")
        pid = _number(row[1])
        if not 0 < pid < 2**32 or pid in pids:
            raise ProbeDeferred("placement_nvidia_process_invalid")
        pids.add(pid)
    return NvidiaObservation(observed, pin.gpu_uuid, total, free, frozenset(pids))


def _query(pin: NvidiaPin, field: str, *, deadline: float) -> str:
    if field not in ("gpu=uuid,memory.total,memory.free", "compute-apps=gpu_uuid,pid"):
        raise InvalidInputError("Unexpected NVIDIA telemetry query")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProbeDeferred("placement_nvidia_timeout")
    system = os.environ.get("SystemRoot")
    if not system or not Path(system).is_absolute():
        raise ProbeDeferred("placement_nvidia_environment")
    # Only the exact pinned local executable and machine-readable queries.
    env = {
        "SystemRoot": system,
        "WINDIR": system,
        "PATH": os.pathsep.join((str(pin.binary.parent), str(Path(system) / "System32"))),
    }
    try:
        result = subprocess.run(
            [
                str(pin.binary),
                "--query-" + field,
                "--format=csv,noheader,nounits",
                "--id=" + pin.gpu_uuid,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=remaining,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if len(result.stdout) > 65536:
            raise ProbeDeferred("placement_nvidia_output_limit")
        return result.stdout.decode("ascii", "strict")
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise ProbeDeferred("placement_nvidia_unavailable") from None


def observe_nvidia(pin: NvidiaPin) -> NvidiaObservation:
    if sys.platform != "win32":
        raise ProbeDeferred("placement_nvidia_unsupported")
    started = time.monotonic()
    if pin.binary.resolve(strict=True) != pin.binary or _digest(pin.binary) != pin.binary_sha256:
        raise ProbeDeferred("placement_nvidia_binary_mismatch")
    deadline = started + 2
    memory = _query(pin, "gpu=uuid,memory.total,memory.free", deadline=deadline)
    processes = _query(pin, "compute-apps=gpu_uuid,pid", deadline=deadline)
    if time.monotonic() > deadline:
        raise ProbeDeferred("placement_nvidia_timeout")
    return parse_nvidia(pin, memory, processes, started)


class HostPhysicalObserver:
    """Uses actual OS RAM and NVIDIA telemetry, not a benchmark RSS estimate."""

    def __init__(
        self, nvidia: NvidiaPin | None, allocation_proof: Callable[[PlacementSpec], AllocationProof]
    ):
        self.nvidia = nvidia
        self.allocation_proof = allocation_proof

    def __call__(self, spec: PlacementSpec, *, cold: bool) -> PhysicalObservation:
        proof = self.allocation_proof(spec)
        now = time.monotonic()
        ram = available_ram_bytes()
        available = None if ram is None else ram // MIB
        if not 0 <= now - proof.observed <= 2 or proof.all_allocations_accounted is not True:
            return PhysicalObservation(proof.observed, available, None, False, False)
        if spec.runner.device == "cpu":
            return PhysicalObservation(min(now, proof.observed), available, None, True, False)
        if (
            self.nvidia is None
            or proof.gpu_exclusive is not True
            or proof.permitted_compute_pids is None
            or (cold and proof.permitted_compute_pids)
        ):
            return PhysicalObservation(proof.observed, available, None, False, False)
        try:
            gpu = observe_nvidia(self.nvidia)
        except (ProbeDeferred, OSError, ValueError):
            return PhysicalObservation(proof.observed, available, None, False, False)
        accounted = gpu.compute_pids <= proof.permitted_compute_pids
        return PhysicalObservation(
            min(now, proof.observed, gpu.observed), available, gpu.free_mib, accounted, accounted
        )
