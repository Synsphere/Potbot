"""Explicit Windows host-owned startup for the narrow creator V5 native runtime.

No model download, provider grant, caller path input, or WSL bridge. Normal
admission only; creator benchmark resource exceptions never apply here.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self
from uuid import uuid4

from potbot.controller.home_ordinary_answer import V5_MODEL_SCOPE
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_ordinary_v5_formal as v5
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation import home_structured_observer_collect as collector
from potbot.evaluation import home_structured_openmp as omp
from potbot.evaluation import publisher_resident_guard as guard
from potbot.evaluation.home_direct_signing import _publish
from potbot.evaluation.publisher_release_catalogue import exact_profile_quality
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models import native_desktop_guard as desktop_guard
from potbot.models.gpu_placement_reservation import reserve_gpu_placement
from potbot.models.native_results import strict_object
from potbot.models.owner_bound_transport import _digest, _process, _tcp_table

_SOURCE = "independent_owner_bound_runtime"
_READINESS_SECONDS = 360
_MAX_HEADER = 256 * 1024 * 1024


class NativeOwnerUnavailable(RuntimeError):
    """Normal prelaunch absence or resource denial; no model request dispatched."""


class NativeOwnerStartupError(StateMismatchError):
    """Owned startup failed before a model request, with private diagnostic detail."""


def _startup_failure(
    directory: Path,
    stage: str,
    error: BaseException,
    cleanup_verified: bool,
) -> None:
    # Never record exception text, traceback, command line, environment values,
    # or raw paths/prompt. Fixed stages and numeric native error codes suffice.
    record: dict[str, Any] = {
        "schema": "potbot.home-native-startup-failure/1",
        "stage": stage,
        "error_kind": type(error).__name__,
        "cleanup_verified": cleanup_verified,
        "model_request_dispatched": False,
    }
    for name in ("winerror", "errno", "returncode"):
        value = getattr(error, name, None)
        if type(value) is int and -(2**31) <= value < 2**32:
            record[name] = value
    _publish(directory / "startup-failure.json", record)


def _need(condition: bool, reason: str) -> None:
    if not condition:
        raise InvalidInputError(reason)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _path(path: Path, directory: bool) -> Path:
    _need(path.is_absolute(), "Explicit absolute native path required")
    resolved = path.resolve(strict=True)
    _need(
        resolved.is_dir() if directory else resolved.is_file(),
        "Native path kind differs",
    )
    return resolved


@dataclass(frozen=True, slots=True)
class NativeOwnerConfig:
    binary: Path
    gguf: Path
    private_root: Path
    temp: Path

    @classmethod
    def read(cls, path: Path) -> NativeOwnerConfig:
        p = _path(path, False)
        _need(p.stat().st_size <= 16384, "Native config too large")
        data = strict_object(p.read_text(encoding="utf8"), maximum=16384)
        _need(
            set(data) == {"binary", "gguf", "private_root", "temp"}
            and all(type(x) is str and 0 < len(x) <= 4096 for x in data.values()),
            "Exact native config fields required",
        )
        value = cls(**{key: Path(val) for key, val in data.items()})
        return value.checked()

    def checked(self) -> NativeOwnerConfig:
        return NativeOwnerConfig(
            _path(self.binary, False),
            _path(self.gguf, False),
            _path(self.private_root, True),
            _path(self.temp, True),
        )


def _private_acl(path: Path) -> None:
    """Observe the actual Windows current-user owner/protected owner-only DACL."""
    _need(sys.platform == "win32", "Windows native owner required")
    home = Path.home().resolve(strict=True)
    _need(
        path.is_relative_to(home)
        and path != home
        and not any(x.casefold() in (".git", "github", "onedrive", "dropbox") for x in path.parts),
        "Native private root must be dedicated under current user profile",
    )
    # Exact local system executable, no profile, no command shell interpolation.
    win = Path(os.environ["SystemRoot"]).resolve(strict=True)
    executable = win / "System32/WindowsPowerShell/v1.0/powershell.exe"
    escaped = str(path).replace("'", "''")
    command = (
        "$ErrorActionPreference='Stop';"
        "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User;"
        f"$p='{escaped}';"
        "$a=[IO.Directory]::GetAccessControl($p);"
        "$r=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]));"
        "if($a.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or "
        "-not $a.AreAccessRulesProtected -or $r.Count -ne 1 -or "
        "$r[0].IdentityReference.Value -ne $sid.Value -or "
        "$r[0].AccessControlType.ToString() -ne 'Allow' -or "
        "$r[0].FileSystemRights.ToString() -ne 'FullControl' -or $r[0].IsInherited -or "
        "$r[0].InheritanceFlags.ToString() -ne 'ContainerInherit, ObjectInherit' -or "
        "$r[0].PropagationFlags.ToString() -ne 'None'){exit 3};[Console]::Write('owner-only')"
    )
    try:
        result = subprocess.run(
            [
                str(executable),
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                base64.b64encode(command.encode("utf-16-le")).decode("ascii"),
            ],
            capture_output=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise NativeOwnerUnavailable("Native private directory ACL unavailable") from e
    if result.returncode != 0 or result.stdout != b"owner-only":
        raise NativeOwnerUnavailable("Native private directory ACL is not exact owner-only")


def _tokenizer(path: Path) -> tuple[str, str]:
    """Exact GGUF3 raw-key hash method used by the qualified native profile.

    Hash type-prefixed raw tokenizer fields, independently hash template string.
    Strict bounded metadata reads; no model inference or parsing tensor payloads.
    """
    with path.open("rb") as stream:

        def read(n: int) -> bytes:
            _need(
                0 <= n <= _MAX_HEADER and stream.tell() + n <= _MAX_HEADER,
                "GGUF metadata extent exceeded",
            )
            raw = stream.read(n)
            _need(len(raw) == n, "Truncated GGUF metadata")
            return raw

        def u32() -> int:
            return int(struct.unpack("<I", read(4))[0])

        def u64() -> int:
            return int(struct.unpack("<Q", read(8))[0])

        def string() -> bytes:
            n = u64()
            _need(n <= 64 * 1024 * 1024, "GGUF string too large")
            return read(n)

        widths = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}

        def skip(t: int, depth: int = 0) -> None:
            _need(depth <= 1, "Unsupported nested GGUF metadata")
            if t in widths:
                read(widths[t])
            elif t == 8:
                string()
            elif t == 9:
                sub = u32()
                n = u64()
                _need(n <= 2_000_000, "GGUF array too large")
                if sub in widths:
                    read(widths[sub] * n)
                else:
                    for _ in range(n):
                        skip(sub, depth + 1)
            else:
                raise InvalidInputError("Unsupported GGUF metadata type")

        _need(read(4) == b"GGUF" and u32() == 3, "Exact GGUF3 required")
        u64()
        count = u64()
        _need(count <= 10000, "GGUF metadata count exceeded")
        mapping: dict[str, str] = {}
        seen: set[str] = set()
        template = None
        for _ in range(count):
            name = string().decode("utf8", errors="strict")
            _need(name not in seen, "Duplicate GGUF metadata key")
            seen.add(name)
            start = stream.tell()
            t = u32()
            skip(t)
            end = stream.tell()
            if name.startswith("tokenizer.") and name != "tokenizer.chat_template":
                stream.seek(start)
                mapping[name] = hashlib.sha256(read(end - start)).hexdigest()
            elif name == "tokenizer.chat_template":
                _need(t == 8, "Native tokenizer template type differs")
                stream.seek(start + 4)
                template = hashlib.sha256(string()).hexdigest()
                _need(stream.tell() == end, "Native template extent differs")
        _need(
            bool(mapping) and template is not None,
            "Native tokenizer or template missing",
        )
        if template is None:
            raise InvalidInputError("Native template missing")
        return hashlib.sha256(canonical_json(mapping).encode()).hexdigest(), template


def _owned_birth(pid: int, binary: Path, binary_sha: str) -> int:
    with _process(pid) as (birth, image, alive):
        _need(
            image == binary and alive() and _digest(image) == binary_sha,
            "Native process identity differs",
        )
        return birth


def _peb_argv(owner: Any) -> list[str]:
    argv = list(owner.cmdline())
    _need(
        bool(argv) and all(type(x) is str for x in argv),
        "Native command line is not textual",
    )
    return argv


def _native_argv(owner: Any, binary: Path) -> list[str]:
    """Agree live psutil command line with independent Windows CIM parse.

    Windows CIM may return no executable path while a process is suspended.
    This checks full live independent identity after resume/readiness; missing
    or contradictory CIM remains a hard rejection, never a fallback.
    """
    argv = _peb_argv(owner)
    win = Path(os.environ["SystemRoot"]).resolve(strict=True)
    powershell = win / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = f"Get-CimInstance Win32_Process -Filter 'ProcessId = {int(owner.pid)}' | Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    raw = subprocess.check_output(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
        text=True,
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    record = json.loads(raw)
    _need(
        type(record) is dict
        and record.get("ProcessId") == owner.pid
        and type(record.get("ExecutablePath")) is str
        and bool(record["ExecutablePath"])
        and type(record.get("CommandLine")) is str
        and bool(record["CommandLine"])
        and Path(record["ExecutablePath"]).resolve(strict=True) == binary,
        "Independent native command owner differs",
    )
    count = ctypes.c_int()
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(ctypes.c_wchar_p)
    ptr = parse(record["CommandLine"], ctypes.byref(count))
    _need(bool(ptr), "Native command line parser failed")
    try:
        _need(
            [ptr[i] for i in range(count.value)] == argv,
            "Independent native command line differs",
        )
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(ctypes.cast(ptr, ctypes.c_void_p))
    return argv


def _module_paths(owner: Any) -> list[Path]:
    return sorted(
        {
            Path(m.path).resolve(strict=True)
            for m in owner.memory_maps(grouped=True)
            if m.path and Path(m.path).suffix.lower() in (".dll", ".exe", ".pyd")
        },
        key=lambda p: str(p).casefold(),
    )


def _modules(owner: Any, binary: Path) -> dict[str, Any]:
    paths = _module_paths(owner)
    _need(binary in paths, "Native executable not mapped")
    rows = []
    for p in paths:
        with p.open("rb") as f:
            stat = os.fstat(f.fileno())
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            after = os.fstat(f.fileno())
        _need(
            (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            "Native dependency changed during hash",
        )
        rows.append(
            {
                "name": p.name,
                "path_sha256": _sha(str(p)),
                "file_sha256": digest,
                "file_bytes": stat.st_size,
            }
        )
    _need(paths == _module_paths(owner), "Native mapped modules changed")
    return {"source": _SOURCE, "modules": rows}


def _initial_environment(config: NativeOwnerConfig) -> dict[str, str]:
    win = Path(os.environ["SystemRoot"]).resolve(strict=True)
    return {
        "SystemRoot": str(win),
        "WINDIR": str(win),
        "PATH": ";".join(map(str, (config.binary.parent, win / "System32", win))),
        "TEMP": str(config.temp),
        "TMP": str(config.temp),
    }


def _environment(
    owner: Any, birth: int, binary: Path, initial: dict[str, str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    values = {k: _sha(v) for k, v in initial.items()}
    raw = owner.environ()
    value = omp.validate_effective_environment(raw, values, owner.pid)
    omp._live_registration(owner.pid, birth, binary.parent / "libomp.dll", value)
    record = {
        "schema": omp.ENV,
        "source": _SOURCE,
        "explicit_allowlist_names": list(omp.NAMES),
        "observed_entries": [{"name": n, "value_sha256": values[n]} for n in omp.NAMES],
        "runtime_additions": {
            "kmp_blocktime_value_sha256": omp.BLOCKTIME_SHA256,
            "libomp_sha256": omp.LIBOMP_SHA256,
            "registration_rule": omp.RULE,
        },
    }
    witness = {
        "schema": omp.WITNESS,
        "source": _SOURCE,
        "pid": owner.pid,
        "creation_ticks": birth,
        "stable_environment_sha256": content_hash(record),
        "initial_suspended_exact": True,
        "initial_keys": list(omp.NAMES),
        "initial_value_hashes": values,
        "effective_exact": True,
        "effective_keys": sorted(n.upper() for n in raw),
        "registration_key": omp._key(owner.pid),
        "registration_value_sha256": _sha(value),
        "registration_shape_valid": True,
        "registration_exact_loaded_module_sha256": omp.LIBOMP_SHA256,
        "registration_pointer_inside_exact_writable_image": True,
        "registration_four_byte_flag_equal": True,
        "blocktime_value_sha256": omp.BLOCKTIME_SHA256,
    }
    del value, raw
    return record, witness


def _owned_health(owner: guard.Owner) -> bool:
    """Bounded zero-content GET on exact established owner socket, no proxy."""
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    target = ("127.0.0.1", guard.PORT)
    client.settimeout(1)
    try:
        try:
            client.connect(target)
        except (ConnectionRefusedError, TimeoutError):
            return False
        local = client.getsockname()
        owner.verify()
        collector._exclusive_pid(_tcp_table(), local, target, owner.pid)
        client.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        reply = http.client.HTTPResponse(client)
        reply.begin()
        raw = reply.read(4097)
        _need(len(raw) <= 4096, "Native health exceeded bound")
        owner.verify()
        if reply.status != 200:
            return False
        return strict_object(raw.decode("utf8"), maximum=4096).get("status") == "ok"
    finally:
        client.close()


class _BasicJobLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IOCounters(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint64)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _ExtendedJobLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicJobLimits),
        ("IoInfo", _IOCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _OwnedJob:
    """Noninheritable Windows Job Object kills this exact child if API exits."""

    def __init__(self, pid: int, birth: int, binary: Path, binary_sha: str):
        _need(
            _owned_birth(pid, binary, binary_sha) == birth,
            "Native process changed before job assignment",
        )
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateJobObjectW
        create.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        create.restype = ctypes.c_void_p
        self._close = kernel.CloseHandle
        self._close.argtypes = [ctypes.c_void_p]
        self._close.restype = ctypes.c_int
        self.handle = create(None, None)
        _need(bool(self.handle), "Native Windows job unavailable")
        proc = None
        try:
            setting = kernel.SetInformationJobObject
            setting.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            setting.restype = ctypes.c_int
            limits = _ExtendedJobLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000
            _need(
                bool(setting(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))),
                "Native job kill-on-close unavailable",
            )
            open_process = kernel.OpenProcess
            open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            open_process.restype = ctypes.c_void_p
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION.
            proc = open_process(0x0100 | 0x0001 | 0x1000, False, pid)
            _need(bool(proc), "Native job exact child handle unavailable")
            _need(
                _owned_birth(pid, binary, binary_sha) == birth,
                "Native process changed before job assignment",
            )
            assign = kernel.AssignProcessToJobObject
            assign.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            assign.restype = ctypes.c_int
            _need(bool(assign(self.handle, proc)), "Native child job assignment failed")
            member = kernel.IsProcessInJob
            member.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int),
            ]
            member.restype = ctypes.c_int
            result = ctypes.c_int(0)
            _need(
                bool(member(proc, self.handle, ctypes.byref(result))) and result.value == 1,
                "Native exact child job membership unverified",
            )
        except BaseException:
            self.close()
            raise
        finally:
            if proc:
                self._close(proc)

    def close(self) -> None:
        if self.handle:
            _need(bool(self._close(self.handle)), "Native job handle close failed")
            self.handle = None


def _stop(process: subprocess.Popen[Any]) -> None:
    """Terminate only the process handle created by this invocation."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def _gguf_stamp(path: Path) -> tuple[int, int, int, int, int]:
    """Retain the exact artifact identity across hash, launch and request."""
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class NativeOwnerSession:
    """Exact observed owner session, not an inference receipt or role grant."""

    def __init__(
        self,
        process: subprocess.Popen[Any],
        owner: guard.Owner,
        baseline: frozenset[int],
        profile: dict[str, Any],
        descriptor: dict[str, Any],
        runtime_environment: dict[str, Any],
        startup_trace: str,
        native_log: Path,
        binary: Path,
        gguf: Path,
        job: _OwnedJob | None = None,
        frontend_resolver: desktop_guard.FrontendResolver | None = None,
        memory_allowance: desktop_guard.DragonQwenMemoryAllowance | None = None,
        cold_observation: guard.HostObservation | None = None,
    ):
        self._process = process
        self._owner = owner
        self._baseline = baseline
        self._profile = profile
        self.descriptor = descriptor
        self.runtime_environment = runtime_environment
        self.startup_trace = startup_trace
        self.native_log = native_log
        self.binary = binary
        self.gguf = gguf
        self._gguf_stamp = _gguf_stamp(gguf)
        self._closed = False
        self._job = job
        self._frontend_resolver = frontend_resolver
        if memory_allowance is not None:
            _need(
                memory_allowance.profile_sha256 == content_hash(profile),
                "Native memory allowance profile changed",
            )
        self._memory_allowance = memory_allowance
        self.resource_policy = (
            desktop_guard.DRAGON_QWEN_POLICY if memory_allowance is not None else "normal"
        )
        self.cold_resource_snapshot = (
            desktop_guard.resource_snapshot(cold_observation)
            if cold_observation is not None
            else None
        )
        self.resident_resource_snapshot: dict[str, int | float] | None = None
        self._reservation: ExitStack | None = None
        self._thread_id = threading.get_ident()

    def guard(self) -> None:
        _need(
            threading.get_ident() == self._thread_id,
            "Native owner observed from foreign thread",
        )
        _need(
            not self._closed and self._process.poll() is None,
            "Native owner session closed",
        )
        _need(_gguf_stamp(self.gguf) == self._gguf_stamp, "Native GGUF artifact changed")
        observed = desktop_guard.resident_admission(
            self._owner,
            self._baseline,
            frontend_resolver=self._frontend_resolver,
            memory_allowance=self._memory_allowance,
        )
        self.resident_resource_snapshot = desktop_guard.resource_snapshot(observed)
        records = self.runtime_environment["actual_profile_records"]
        omp.recheck_live(
            records["child_environment"],
            self.descriptor,
            self.runtime_environment["runtime_environment_witness"],
            records["loaded_dependencies"]["modules"],
            self.binary,
        )
        _need(
            collector._log_identity(self.native_log)
            == self.runtime_environment["native_log_identity_sha256"],
            "Native owner trace identity changed",
        )

    def close(self) -> None:
        _need(
            threading.get_ident() == self._thread_id,
            "Native owner closed from foreign thread",
        )
        if not self._closed:
            try:
                _stop(self._process)
            finally:
                if self._job is not None:
                    self._job.close()
            if self._reservation is not None:
                self._reservation.close()
                self._reservation = None
            self._closed = True

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def start_owned_native(
    config: NativeOwnerConfig,
    profile: dict[str, Any],
    *,
    frontend_resolver: desktop_guard.FrontendResolver | None = None,
    allow_qwen_dragon_memory_pressure: bool = False,
) -> NativeOwnerSession:
    """Reserve, launch suspended, prove exact qualified identity, then return owned child."""
    if sys.platform != "win32":
        raise NativeOwnerUnavailable("Windows host native runtime required")
    config = config.checked()
    _private_acl(config.private_root)
    _private_acl(config.temp)
    profile = v5.checked_profile(profile)
    if exact_profile_quality(profile, model_scope=V5_MODEL_SCOPE, difficulty="standard") is None:
        raise NativeOwnerUnavailable("Exact creator profile is not qualified")
    try:
        memory_allowance = desktop_guard.dragon_qwen_allowance(
            profile,
            allow_qwen_dragon_memory_pressure,
            frontend_resolver,
        )
    except InvalidInputError as error:
        raise NativeOwnerUnavailable("Exact Dragon Qwen memory allowance unavailable") from error
    p = profile["base_native_profile"]
    m = p["model"]
    r = p["runtime"]
    try:
        with ExitStack() as reservation:
            reservation.enter_context(reserve_gpu_placement())
            try:
                desktop_guard.cold_admission(
                    frontend_resolver=frontend_resolver, memory_allowance=memory_allowance
                )
            except (InvalidInputError, ProbeDeferred) as e:
                raise NativeOwnerUnavailable(
                    "Normal native cold resource admission unavailable"
                ) from e
            artifact_stamp = _gguf_stamp(config.gguf)
            _need(
                collector._hash_file(config.gguf, m["gguf_bytes"]) == m["gguf_sha256"]
                and _digest(config.binary) == r["binary_sha256"],
                "Native artifact differs",
            )
            tokenizer, template = _tokenizer(config.gguf)
            _need(
                tokenizer == m["tokenizer_sha256"] and template == m["chat_template_sha256"],
                "Native tokenizer/template differs",
            )
            _need(
                _gguf_stamp(config.gguf) == artifact_stamp,
                "Native GGUF changed during verification",
            )
            env = _initial_environment(config)
            normalized = {k.upper(): v for k, v in env.items()}
            expected_env = {
                "schema": omp.ENV,
                "source": _SOURCE,
                "explicit_allowlist_names": list(omp.NAMES),
                "observed_entries": [
                    {"name": n, "value_sha256": _sha(normalized[n])} for n in omp.NAMES
                ],
                "runtime_additions": {
                    "kmp_blocktime_value_sha256": omp.BLOCKTIME_SHA256,
                    "libomp_sha256": omp.LIBOMP_SHA256,
                    "registration_rule": omp.RULE,
                },
            }
            _need(
                content_hash(expected_env) == r["environment_sha256"],
                "Configured native environment differs from creator profile",
            )
            args = [str(config.binary)] + [
                str(config.gguf) if x == "@VERIFIED_GGUF_PATH@" else x
                for x in p["native_token_integrity"]["launch_descriptor"]["argv"]
            ]
            session = config.private_root / ("native-owner-" + uuid4().hex)
            session.mkdir(exist_ok=False)
            native_log = session / "native.log"
            process: subprocess.Popen[Any] | None = None
            job = None
            stage = "final_cold_admission"
            try:
                try:
                    baseline = desktop_guard.cold_admission(
                        frontend_resolver=frontend_resolver, memory_allowance=memory_allowance
                    )
                except (InvalidInputError, ProbeDeferred) as e:
                    raise NativeOwnerUnavailable(
                        "Normal native final cold admission unavailable"
                    ) from e
                # The parent private ACL already grants only the same user and inheritance.
                stage = "artifact_before_spawn"
                _need(
                    _gguf_stamp(config.gguf) == artifact_stamp,
                    "Native GGUF changed before launch",
                )
                stage = "spawn_suspended"
                with native_log.open("xb") as stream:
                    process = subprocess.Popen(
                        args,
                        stdout=stream,
                        stderr=stream,
                        cwd=config.binary.parent,
                        env=env,
                        creationflags=subprocess.CREATE_NO_WINDOW | 4,
                    )
                import psutil  # type: ignore[import-untyped]

                stage = "process_identity"
                owner = psutil.Process(process.pid)
                birth = _owned_birth(process.pid, config.binary, r["binary_sha256"])
                stage = "initial_environment"
                initial = owner.environ()
                actual = {k.upper(): v for k, v in initial.items()}
                _need(
                    len(initial) == len(actual)
                    and actual == normalized
                    and _owned_birth(process.pid, config.binary, r["binary_sha256"]) == birth,
                    "Exact suspended native environment differs",
                )
                del initial, actual
                stage = "suspended_peb_command"
                # Kernel image/FILETIME check above is independent of the
                # actual suspended PEB command line; CIM isn't reliable until
                # the child has resumed. Match the complete expected argv now.
                argv = _peb_argv(owner)
                _need(
                    argv == args
                    and len(argv) > 2
                    and Path(argv[0]).resolve(strict=True) == config.binary
                    and Path(argv[2]).resolve(strict=True) == config.gguf
                    and _owned_birth(process.pid, config.binary, r["binary_sha256"]) == birth,
                    "Native command path differs",
                )
                descriptor_argv = {
                    "binary_sha256": r["binary_sha256"],
                    "gguf_sha256": m["gguf_sha256"],
                    "argv": [
                        "@VERIFIED_GGUF_PATH@" if i == 1 else x for i, x in enumerate(argv[1:])
                    ],
                }
                _need(
                    descriptor_argv == p["native_token_integrity"]["launch_descriptor"],
                    "Native command differs",
                )
                stage = "job_assignment"
                job = _OwnedJob(process.pid, birth, config.binary, r["binary_sha256"])
                stage = "artifact_before_resume"
                _need(
                    _gguf_stamp(config.gguf) == artifact_stamp,
                    "Native GGUF changed before resume",
                )
                stage = "resume_child"
                owner.resume()
                stage = "owner_readiness"
                exact = guard.Owner(process.pid, birth, config.binary, r["binary_sha256"])
                deadline = time.monotonic() + _READINESS_SECONDS
                while time.monotonic() < deadline:
                    _need(process.poll() is None, "Native process exited before readiness")
                    sockets = owner.net_connections(kind="tcp")
                    if any(
                        x.status == "LISTEN"
                        and x.laddr.ip == "127.0.0.1"
                        and x.laddr.port == guard.PORT
                        for x in sockets
                    ) and _owned_health(exact):
                        break
                    time.sleep(0.5)
                else:
                    raise InvalidInputError("Native startup readiness deadline")
                stage = "resident_admission"
                observed = desktop_guard.resident_admission(
                    exact,
                    baseline.gpu_compute_pids,
                    frontend_resolver=frontend_resolver,
                    memory_allowance=memory_allowance,
                )
                stage = "startup_trace"
                _need(native_log.stat().st_size <= 65536, "Native startup trace too large")
                startup = native_log.read_text(encoding="utf8")
                collector._validate_startup(startup)
                stage = "live_independent_command"
                _need(
                    _native_argv(owner, config.binary) == argv
                    and _owned_birth(process.pid, config.binary, r["binary_sha256"]) == birth,
                    "Native command or process changed after readiness",
                )
                stage = "effective_runtime_profile"
                environment, witness = _environment(owner, birth, config.binary, normalized)
                deps = _modules(owner, config.binary)
                records = {
                    "loaded_dependencies": deps,
                    "child_environment": environment,
                    "renderer": {
                        "source": _SOURCE,
                        "tokenizer_sha256": tokenizer,
                        "template_sha256": template,
                        "structured_suffix_sha256": profile["system_suffix_sha256"],
                        "template_kwargs": p["generation"]["template_kwargs"],
                        "reasoning_format": "none",
                    },
                    "device": guard.observed_device_record(startup, observed),
                }
                stage = "validate_runtime_profile"
                collector.validate_profile_records(profile, records)
                descriptor = {
                    "schema": receipts.PROCESS_OPENMP,
                    "pid": process.pid,
                    "creation_ticks": birth,
                    "binary_sha256": r["binary_sha256"],
                    "launch_sha256": content_hash(descriptor_argv),
                    "runtime_sha256": content_hash(r),
                    "gguf_sha256": m["gguf_sha256"],
                    "tokenizer_sha256": tokenizer,
                    "template_sha256": template,
                    "runtime_environment_witness_sha256": content_hash(witness),
                }
                receipts.process_identity(profile, descriptor)
                runtime = {
                    "descriptor": descriptor,
                    "observed_launch_descriptor": descriptor_argv,
                    "actual_environment_sha256": content_hash(environment),
                    "actual_device_configuration_sha256": content_hash(records["device"]),
                    "explicit_child_environment_verified": True,
                    "native_log_identity_sha256": collector._log_identity(native_log),
                    "actual_profile_records": records,
                    "runtime_environment_witness": witness,
                }
                result = NativeOwnerSession(
                    process,
                    exact,
                    baseline.gpu_compute_pids,
                    profile,
                    descriptor,
                    runtime,
                    startup,
                    native_log,
                    config.binary,
                    config.gguf,
                    job,
                    frontend_resolver,
                    memory_allowance,
                    baseline,
                )
                _need(
                    result._gguf_stamp == artifact_stamp,
                    "Native GGUF changed during startup",
                )
                stage = "final_owner_guard"
                result.guard()
                result._reservation = reservation.pop_all()
                return result
            except BaseException as error:
                cleanup_verified = process is None
                try:
                    if process is not None:
                        _stop(process)
                        cleanup_verified = process.poll() is not None
                finally:
                    try:
                        if job is not None:
                            job.close()
                    except BaseException:
                        cleanup_verified = False
                        raise
                    finally:
                        _startup_failure(session, stage, error, cleanup_verified)
                if isinstance(error, NativeOwnerUnavailable) or not isinstance(error, Exception):
                    raise
                raise NativeOwnerStartupError(
                    "Managed native owner startup did not complete."
                ) from error
    except ProbeDeferred as e:
        raise NativeOwnerUnavailable("Host GPU placement reservation unavailable") from e
