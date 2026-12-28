"""Publisher-only exact host admission and stable native startup observation.

No launch, inference, process termination, external service, keys, or retry.
A resource/identity/observation error stops collection rather than weakening
its scope. A healthy sample is only valid at that admission boundary.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.models.owner_bound_transport import _digest, _process

GIB = 2**30
COLD_RAM = 18 * GIB
RESIDENT_RAM = 12 * GIB
COLD_GPU_MIB = 5100
BOUNDED_CREATOR_COLD_GPU_MIB = 4500
RESIDENT_GPU_MIB = 1500
SEGMENT_RESOURCE_POLICY = "no_conservative_memory_floors"
C_DISK_MIN = 10 * GIB
# Strictly greater than .30 GiB, without float rounding of byte threshold.
Z_DISK_MIN_TIMES_TEN = 3 * GIB
MAX_TEMP_C = 78
MAX_GPU_UTIL_PERCENT = 85
PORT = 11457
RELEVANT_PORTS = frozenset((3100, 11438, 11439, 11441, 11453, 11455, 11457, 11458))
SHA = re.compile(r"[a-f0-9]{64}")
GPU_UUID_SHA256 = "38b6979823989652ffc154c3013b131a3498d8d119f950f19298e5f28d2b1e66"
DRIVER_VERSION = "621.47"


@dataclass(frozen=True)
class Listener:
    host: str
    port: int
    pid: int | None


@dataclass(frozen=True)
class HostObservation:
    ram_available_bytes: int
    c_available_bytes: int
    z_available_bytes: int
    gpu_index: int
    gpu_uuid_sha256: str
    driver_version: str
    gpu_free_mib: int
    gpu_util_percent: float
    gpu_temp_c: float
    gpu_compute_pids: frozenset[int]
    model_process_pids: frozenset[int]
    listeners: tuple[Listener, ...]


@dataclass(frozen=True)
class Owner:
    pid: int
    creation_ticks: int
    binary: Path
    binary_sha256: str

    def verify(self) -> None:
        require(
            type(self.pid) is int
            and self.pid > 0
            and type(self.creation_ticks) is int
            and self.creation_ticks > 0
            and SHA.fullmatch(self.binary_sha256) is not None,
            "Invalid exact native owner",
        )
        path = self.binary.resolve(strict=True)
        with _process(self.pid) as (birth, image, alive):
            require(
                birth == self.creation_ticks
                and image == path
                and _digest(image) == self.binary_sha256
                and alive(),
                "Publisher native owner identity changed",
            )


def _finite(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _pids(values: frozenset[int]) -> bool:
    return type(values) is frozenset and all(type(p) is int and p > 0 for p in values)


def require_admission(
    observation: HostObservation,
    *,
    owner_pid: int | None = None,
    baseline_compute_pids: frozenset[int] | None = None,
    cold_gpu_floor_mib: int = COLD_GPU_MIB,
    resource_policy: str | None = None,
) -> None:
    """Cold if owner absent, resident only for the specified owned live PID.

    All relevant listening endpoints other than the exact owned loopback
    listener are fenced, even an idle foreign listener. This is deliberately
    stricter publisher isolation, not permission to probe or terminate it.
    """
    o = observation
    resident = owner_pid is not None
    segment = resource_policy == SEGMENT_RESOURCE_POLICY
    require(resource_policy is None or segment, "Unknown publisher resource policy")
    require(
        type(cold_gpu_floor_mib) is int
        and cold_gpu_floor_mib in (COLD_GPU_MIB, BOUNDED_CREATOR_COLD_GPU_MIB)
        and (not resident or cold_gpu_floor_mib == COLD_GPU_MIB)
        and (not segment or cold_gpu_floor_mib == COLD_GPU_MIB),
        "Invalid bounded creator cold GPU allowance",
    )
    require(
        type(o.ram_available_bytes) is int
        and o.ram_available_bytes >= (0 if segment else RESIDENT_RAM if resident else COLD_RAM)
        and type(o.c_available_bytes) is int
        and o.c_available_bytes > C_DISK_MIN
        and type(o.z_available_bytes) is int
        and o.z_available_bytes * 10 > Z_DISK_MIN_TIMES_TEN,
        "Publisher physical RAM or disk guard failed",
    )
    require(
        type(o.gpu_index) is int
        and o.gpu_index == 0
        and o.gpu_uuid_sha256 == GPU_UUID_SHA256
        and o.driver_version == DRIVER_VERSION
        and type(o.gpu_free_mib) is int
        and o.gpu_free_mib
        >= (0 if segment else RESIDENT_GPU_MIB if resident else cold_gpu_floor_mib)
        and _finite(o.gpu_util_percent)
        and 0 <= o.gpu_util_percent < MAX_GPU_UTIL_PERCENT
        and _finite(o.gpu_temp_c)
        and 0 <= o.gpu_temp_c < MAX_TEMP_C,
        "Publisher exact device or GPU resource guard failed",
    )
    require(
        _pids(o.gpu_compute_pids) and _pids(o.model_process_pids),
        "Invalid observed process set",
    )
    require(
        type(o.listeners) is tuple and all(type(x) is Listener for x in o.listeners),
        "Invalid observed listener set",
    )
    listeners = [x for x in o.listeners if x.port in RELEVANT_PORTS]
    if not resident:
        require(
            baseline_compute_pids is None and not o.model_process_pids and not listeners,
            "Publisher cold endpoint or model ownership is occupied",
        )
        return
    require(
        type(owner_pid) is int
        and owner_pid > 0
        and baseline_compute_pids is not None
        and _pids(baseline_compute_pids)
        and owner_pid not in baseline_compute_pids,
        "Publisher resident ownership baseline missing or invalid",
    )
    require(
        o.model_process_pids == frozenset((owner_pid,))
        and owner_pid in o.gpu_compute_pids
        and not (o.gpu_compute_pids - baseline_compute_pids - {owner_pid}),
        "Publisher competing or unverified resident compute owner",
    )
    require(
        listeners == [Listener("127.0.0.1", PORT, owner_pid)],
        "Publisher resident listener ownership differs or competing endpoint occupied",
    )


def _smi(arguments: list[str]) -> str:
    require(sys.platform == "win32", "Publisher native guard requires Windows")
    executable = Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe"
    require(executable.is_file(), "Native GPU observation unavailable")
    return subprocess.check_output(
        [str(executable), *arguments, "--format=csv,noheader,nounits"],
        text=True,
        timeout=8,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()


def observe_host() -> HostObservation:
    """Read only observed host metrics, no endpoint HTTP or process mutation."""
    require(sys.platform == "win32", "Publisher native guard requires Windows")
    import psutil

    lines = _smi(
        ["--query-gpu=index,uuid,driver_version,memory.free,utilization.gpu,temperature.gpu"]
    ).splitlines()
    require(len(lines) == 1, "Expected one exact native GPU")
    row = [x.strip() for x in lines[0].split(",")]
    require(
        len(row) == 6 and re.fullmatch(r"GPU-[a-fA-F0-9-]+", row[1]) is not None,
        "Invalid GPU observation",
    )
    index, uuid, driver, free, util, temp = row
    require(index.isdigit() and free.isdigit(), "Invalid GPU ordinal or free memory")
    computed = _smi(["--query-compute-apps=pid"]).splitlines()
    require(
        all(x.strip().isdigit() for x in computed),
        "Unverified GPU compute PID observation",
    )
    compute = frozenset(int(x.strip()) for x in computed)
    model_pids = set()
    # Only executable names, never unrelated command lines or environment.
    for p in psutil.process_iter(["name"]):
        try:
            if "llama" in p.name().casefold() or "ollama" in p.name().casefold():
                model_pids.add(p.pid)
        except psutil.NoSuchProcess:
            continue
    listeners = []
    for con in psutil.net_connections(kind="inet"):
        if (
            con.status != psutil.CONN_LISTEN
            or not con.laddr
            or con.laddr.port not in RELEVANT_PORTS
        ):
            continue
        listeners.append(Listener(con.laddr.ip, con.laddr.port, con.pid))
    return HostObservation(
        ram_available_bytes=psutil.virtual_memory().available,
        c_available_bytes=shutil.disk_usage("C:/").free,
        z_available_bytes=shutil.disk_usage("Z:/").free,
        gpu_index=int(index),
        gpu_uuid_sha256=hashlib.sha256(uuid.encode()).hexdigest(),
        driver_version=driver,
        gpu_free_mib=int(free),
        gpu_util_percent=float(util),
        gpu_temp_c=float(temp),
        gpu_compute_pids=compute,
        model_process_pids=frozenset(model_pids),
        listeners=tuple(listeners),
    )


def cold_admission(
    *,
    cold_gpu_floor_mib: int = COLD_GPU_MIB,
    resource_policy: str | None = None,
    observer: Callable[[HostObservation], None] | None = None,
) -> HostObservation:
    observation = observe_host()
    if observer is not None:
        observer(observation)
    require_admission(
        observation,
        cold_gpu_floor_mib=cold_gpu_floor_mib,
        resource_policy=resource_policy,
    )
    return observation


def resident_admission(
    owner: Owner,
    baseline_compute_pids: frozenset[int],
    *,
    resource_policy: str | None = None,
    observer: Callable[[HostObservation], None] | None = None,
) -> HostObservation:
    owner.verify()
    observation = observe_host()
    if observer is not None:
        observer(observation)
    require_admission(
        observation,
        owner_pid=owner.pid,
        baseline_compute_pids=baseline_compute_pids,
        resource_policy=resource_policy,
    )
    owner.verify()
    return observation


# Stable extraction from the exact pinned b12977 native startup log. A raw
# time prefix/free memory reading is not a configuration pin. Every expected
# record must occur exactly once, and malformed/conflicting duplicates reject.
_PREFIX = r"[0-9]+\.[0-9]{2}\.[0-9]{3}\.[0-9]{3} I "
_STARTUP_FIELDS = (
    (
        "offloaded",
        "load_tensors: offloaded ",
        r"load_tensors: offloaded ([0-9]+)/([0-9]+) layers to GPU",
    ),
    ("context", "llama_context: n_ctx ", r"llama_context: n_ctx\s*=\s*([0-9]+)"),
    (
        "threads",
        "cmn  common_param: system_info:",
        r"cmn  common_param: system_info: n_threads = ([0-9]+) \(n_threads_batch = ([0-9]+)\) / [0-9]+ \| .+",
    ),
    (
        "device",
        "llama_prepare_model_devices: using device ",
        r"llama_prepare_model_devices: using device CUDA([0-9]+) \([^\r\n]+\) \([0-9A-Fa-f:.]+\) - [0-9]+ MiB free",
    ),
)


def normalize_startup_device_trace(trace: str) -> dict[str, int]:
    require(
        type(trace) is str and 0 < len(trace.encode("utf-8")) <= 65536,
        "Invalid bounded native startup trace",
    )
    lines = trace.splitlines()
    values: dict[str, tuple[int, ...]] = {}
    for name, marker, pattern in _STARTUP_FIELDS:
        found = [line for line in lines if marker in line]
        require(len(found) == 1, "Missing or duplicate native device startup record")
        match = re.fullmatch(_PREFIX + pattern, found[0])
        require(match is not None, "Malformed native device startup record")
        values[name] = tuple(int(x) for x in match.groups())  # type: ignore[union-attr]
    facts = {
        "gpu_index": values["device"][0],
        "offload_layers": values["offloaded"][0],
        "total_layers": values["offloaded"][1],
        "context_tokens": values["context"][0],
        "threads": values["threads"][0],
        "threads_batch": values["threads"][1],
    }
    require(
        facts
        == {
            "gpu_index": 0,
            "offload_layers": 16,
            "total_layers": 33,
            "context_tokens": 4096,
            "threads": 2,
            "threads_batch": 2,
        },
        "Native device/placement/context/thread startup differs from exact profile",
    )
    return facts


def observed_device_record(trace: str, observation: HostObservation) -> dict[str, Any]:
    """Stable collector record from actual exact log and GPU identity."""
    facts = normalize_startup_device_trace(trace)
    require(
        observation.gpu_index == 0
        and observation.gpu_uuid_sha256 == GPU_UUID_SHA256
        and observation.driver_version == DRIVER_VERSION,
        "Observed GPU identity differs from exact profile",
    )
    return {
        "source": "independent_owner_bound_runtime",
        "gpu_index": 0,
        "gpu_uuid_sha256": observation.gpu_uuid_sha256,
        "driver_version": observation.driver_version,
        "gpu_layers": facts["offload_layers"],
        "context_tokens": facts["context_tokens"],
        "threads": facts["threads"],
        "observed_offload_trace_sha256": content_hash(facts),
    }


COLD_BASELINE = "potbot.publisher-native-cold-baseline/1"
BOUNDED_COLD_BASELINE = "potbot.publisher-native-cold-baseline/2"
SEGMENT_COLD_BASELINE = "potbot.publisher-native-cold-baseline/3"


def manifest_cold_gpu_floor(manifest: dict[str, Any]) -> int:
    """An explicit V5 publisher-only manifest allowance, never a global default."""
    if "publisher_cold_gpu_floor_mib" not in manifest:
        return COLD_GPU_MIB
    floor = manifest["publisher_cold_gpu_floor_mib"]
    require(
        manifest.get("schema") == "potbot.home-ordinary-verified-v5-predispatch-manifest/1"
        and type(floor) is int
        and floor == BOUNDED_CREATOR_COLD_GPU_MIB,
        "Invalid manifest cold GPU allowance",
    )
    return floor


def _segment_policy(
    resource_policy: str | None, cold_gpu_floor_mib: int, manifest_sha256: str | None
) -> bool:
    require(
        resource_policy is None or resource_policy == SEGMENT_RESOURCE_POLICY,
        "Unknown publisher resource policy",
    )
    segment = resource_policy == SEGMENT_RESOURCE_POLICY
    if segment:
        require(
            type(cold_gpu_floor_mib) is int
            and cold_gpu_floor_mib == COLD_GPU_MIB
            and type(manifest_sha256) is str
            and SHA.fullmatch(manifest_sha256) is not None,
            "Segment resource policy requires exact manifest commitment",
        )
    return segment


def _bounded_policy(cold_gpu_floor_mib: int, manifest_sha256: str | None) -> bool:
    require(
        type(cold_gpu_floor_mib) is int
        and cold_gpu_floor_mib in (COLD_GPU_MIB, BOUNDED_CREATOR_COLD_GPU_MIB),
        "Invalid cold GPU allowance",
    )
    bounded = cold_gpu_floor_mib == BOUNDED_CREATOR_COLD_GPU_MIB
    require(
        (bounded and type(manifest_sha256) is str and SHA.fullmatch(manifest_sha256) is not None)
        or (not bounded and manifest_sha256 is None),
        "Bounded allowance needs exact creator manifest commitment",
    )
    return bounded


_BASELINE_FIELDS = {
    "schema",
    "source",
    "observed_at",
    "ram_available_bytes",
    "c_available_bytes",
    "z_available_bytes",
    "gpu_index",
    "gpu_uuid_sha256",
    "driver_version",
    "gpu_free_mib",
    "gpu_util_percent",
    "gpu_temp_c",
    "gpu_compute_pids",
    "model_process_pids",
    "listeners",
}
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def cold_baseline_record(
    observation: HostObservation,
    observed_at: datetime,
    *,
    cold_gpu_floor_mib: int = COLD_GPU_MIB,
    manifest_sha256: str | None = None,
    resource_policy: str | None = None,
) -> dict[str, Any]:
    """A checked actual cold observation to retain before creating the owner.

    The caller must use actual cold_admission() output, record the actual UTC,
    and durably publish before process creation. This is a record format,
    not proof that a caller-supplied object was genuinely observed.
    """
    segment = _segment_policy(resource_policy, cold_gpu_floor_mib, manifest_sha256)
    bounded = False if segment else _bounded_policy(cold_gpu_floor_mib, manifest_sha256)
    require_admission(
        observation,
        cold_gpu_floor_mib=cold_gpu_floor_mib,
        resource_policy=resource_policy,
    )
    require(
        type(observed_at) is datetime and observed_at.tzinfo is UTC,
        "Expected actual UTC cold baseline timestamp",
    )
    o = observation
    return {
        "schema": SEGMENT_COLD_BASELINE
        if segment
        else BOUNDED_COLD_BASELINE
        if bounded
        else COLD_BASELINE,
        **(
            {"resource_policy": resource_policy, "manifest_sha256": manifest_sha256}
            if segment
            else {}
        ),
        **(
            {
                "cold_gpu_floor_mib": cold_gpu_floor_mib,
                "manifest_sha256": manifest_sha256,
            }
            if bounded
            else {}
        ),
        "source": "independent_owner_bound_runtime",
        "observed_at": observed_at.isoformat(),
        "ram_available_bytes": o.ram_available_bytes,
        "c_available_bytes": o.c_available_bytes,
        "z_available_bytes": o.z_available_bytes,
        "gpu_index": o.gpu_index,
        "gpu_uuid_sha256": o.gpu_uuid_sha256,
        "driver_version": o.driver_version,
        "gpu_free_mib": o.gpu_free_mib,
        "gpu_util_percent": o.gpu_util_percent,
        "gpu_temp_c": o.gpu_temp_c,
        "gpu_compute_pids": sorted(o.gpu_compute_pids),
        "model_process_pids": [],
        "listeners": [],
    }


def validate_cold_baseline(
    raw: object,
    expected_sha256: str,
    owner_creation_ticks: int,
    now: datetime,
    *,
    cold_gpu_floor_mib: int = COLD_GPU_MIB,
    manifest_sha256: str | None = None,
    resource_policy: str | None = None,
) -> frozenset[int]:
    """Reconcile strict prelaunch baseline/hash/time with actual exact owner ticks."""
    segment = _segment_policy(resource_policy, cold_gpu_floor_mib, manifest_sha256)
    bounded = False if segment else _bounded_policy(cold_gpu_floor_mib, manifest_sha256)
    row = fields(
        raw,
        _BASELINE_FIELDS
        | (
            {"resource_policy", "manifest_sha256"}
            if segment
            else {"cold_gpu_floor_mib", "manifest_sha256"}
            if bounded
            else set()
        ),
        "publisher cold baseline",
    )
    require(
        row["schema"]
        == (
            SEGMENT_COLD_BASELINE
            if segment
            else BOUNDED_COLD_BASELINE
            if bounded
            else COLD_BASELINE
        )
        and (
            not segment
            or (
                row["resource_policy"] == resource_policy
                and row["manifest_sha256"] == manifest_sha256
            )
        )
        and (
            not bounded
            or (
                type(row["cold_gpu_floor_mib"]) is int
                and row["cold_gpu_floor_mib"] == cold_gpu_floor_mib
                and row["manifest_sha256"] == manifest_sha256
            )
        )
        and row["source"] == "independent_owner_bound_runtime"
        and type(expected_sha256) is str
        and SHA.fullmatch(expected_sha256) is not None
        and content_hash(row) == expected_sha256
        and type(row["observed_at"]) is str
        and type(now) is datetime
        and now.tzinfo is UTC
        and type(owner_creation_ticks) is int
        and owner_creation_ticks > 0
        and row["model_process_pids"] == []
        and row["listeners"] == [],
        "Invalid publisher cold baseline identity",
    )
    stamp = datetime.fromisoformat(row["observed_at"])
    require(
        stamp.tzinfo is UTC
        and stamp.isoformat() == row["observed_at"]
        and timedelta(0) <= now - stamp < timedelta(minutes=10),
        "Publisher cold baseline timestamp is stale or not canonical UTC",
    )
    elapsed = stamp - _FILETIME_EPOCH
    ticks = (elapsed.days * 86400 + elapsed.seconds) * 10_000_000 + elapsed.microseconds * 10
    require(ticks < owner_creation_ticks, "Cold baseline must precede exact owner creation")
    pids = row["gpu_compute_pids"]
    require(
        type(pids) is list
        and all(type(x) is int and x > 0 for x in pids)
        and pids == sorted(set(pids)),
        "Unverified cold baseline compute PID set",
    )
    obs = HostObservation(
        ram_available_bytes=row["ram_available_bytes"],
        c_available_bytes=row["c_available_bytes"],
        z_available_bytes=row["z_available_bytes"],
        gpu_index=row["gpu_index"],
        gpu_uuid_sha256=row["gpu_uuid_sha256"],
        driver_version=row["driver_version"],
        gpu_free_mib=row["gpu_free_mib"],
        gpu_util_percent=row["gpu_util_percent"],
        gpu_temp_c=row["gpu_temp_c"],
        gpu_compute_pids=frozenset(pids),
        model_process_pids=frozenset(),
        listeners=(),
    )
    require_admission(obs, cold_gpu_floor_mib=cold_gpu_floor_mib, resource_policy=resource_policy)
    return obs.gpu_compute_pids
