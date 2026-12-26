"""Operator-owned Linux Cog worker audit and read-only utilisation projection.

The trace process is launched by the trusted supervisor *outside* Bubblewrap,
following the whole fork tree from its first syscall. Every descendant inherits
an operator-created cgroup-v2 leaf before exec. The sandbox has no cgroup or
operator audit mount. Raw traces can contain secrets; NEVER publish them in UI.

Strict accounting: cgroup CPU/IO lifetime totals and system load are kernel
counters; individual PID CPU, peak RSS and I/O exit totals are supplied by
Linux taskstats (registered BEFORE worker spawn). /proc is still used only for
live observations. The syscall/file history is traced, not sampled. A monitor
fault fences completion. A pinned native helper joins the operator-owned
cgroup BEFORE executing strace (no Python preexec_fn).
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import select
import stat
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError
from potbot.tools.scoped_launcher import ScopedWorkerLaunch
from potbot.tools.scoped_taskstats import ScopedTaskstatsClient
from potbot.tools.taskstats_exit import TaskstatsExitStream
from potbot.tools.worker_audit import (
    _TERMINAL,
    file_access_index,
    normal_group_waits,
    process_tree,
    read_trace_tail,
    write_process_tree,
)

_TRACE_LINE = re.compile(r"^\s*(?P<stamp>\d+\.\d+)\s+(?P<call>[A-Za-z_][A-Za-z_0-9]*)\(")
_TRACE_RESUMED = re.compile(
    r"^\s*(?P<stamp>\d+\.\d+)\s+<\.\.\.\s+(?P<call>[A-Za-z_][A-Za-z_0-9]*) resumed>(?P<rest>.*)$"
)
_TRACE_END_TIME = re.compile(r"\s<(?P<seconds>\d+\.\d+)>\s*$")
# These modify both the source *and* the destination pathname.
_DUAL_PATH = frozenset({"rename", "renameat", "renameat2", "link", "linkat"})
_UNFINISHED = "<unfinished ...>"
_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_FD_PATH = re.compile(r"\b\d+<(/[^>]{1,8192})>")
_PID = re.compile(r"[1-9][0-9]{0,9}\Z")
_STRACE_FLAGS = ("-f", "-ff", "-q", "-ttt", "-T", "-yy", "-s", "4096")
_STRACE_PID_NAMESPACE = "--pidns-translation"
_MAX_TRACE = 256 * 1024 * 1024  # Per worker; never silently drop audit events.
_MAX_JSON = 96 * 1024
# Allow the already audited child to schedule and emit its first trace under load.
_GUI_STARTUP_TIMEOUT = 25.0


def _private_root(path: Path) -> Path:
    if not path.is_absolute() or not path.is_dir() or path.is_symlink():
        raise ScopeDeniedError("operator audit root must be a real provisioned absolute directory")
    absolute = path.resolve(strict=True)
    if absolute != path or stat.S_IMODE(path.stat().st_mode) != 0o700:
        raise ScopeDeniedError("operator audit root must have exact 0700 permissions")
    return absolute


def _safe_write(path: Path, value: dict[str, Any]) -> None:
    """Atomic, mode-0600, no-follow replacement in an operator-private directory."""
    data = (
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()
    if len(data) > _MAX_JSON:
        raise CapabilityUnavailableError("telemetry state exceeds safety limit")
    temporary = path.with_name("." + path.name + "." + uuid4().hex)
    fd = os.open(
        temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if path.is_symlink():
            raise ScopeDeniedError("operator telemetry path redirected")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _safe_read(path: Path) -> dict[str, Any]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fileinfo = os.fstat(fd)
        if (
            not stat.S_ISREG(fileinfo.st_mode)
            or fileinfo.st_size > _MAX_JSON
            or fileinfo.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise ScopeDeniedError("telemetry file permissions or size invalid")
        raw = os.read(fd, _MAX_JSON + 1)
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("telemetry envelope is not an object")
        return result
    finally:
        os.close(fd)


def _counter_file(path: Path) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in path.read_text(encoding="ascii").splitlines():
        tokens = line.split()
        if len(tokens) == 2 and re.fullmatch(r"[a-z_]+", tokens[0]) and tokens[1].isdigit():
            result[tokens[0]] = int(tokens[1])
    return result


def _cgroup_usage(path: Path) -> dict[str, int]:
    cpu = _counter_file(path / "cpu.stat")
    required = {"usage_usec", "user_usec", "system_usec"}
    if not required.issubset(cpu):
        raise CapabilityUnavailableError("cgroup-v2 CPU accounting unavailable")
    io_read = io_write = 0
    io_path = path / "io.stat"
    if not io_path.is_file():
        raise CapabilityUnavailableError("cgroup-v2 IO accounting unavailable")
    for line in io_path.read_text(encoding="ascii").splitlines():
        for part in line.split()[1:]:
            key, sep, raw = part.partition("=")
            if sep and raw.isdigit():
                if key == "rbytes":
                    io_read += int(raw)
                elif key == "wbytes":
                    io_write += int(raw)

    def scalar(name: str) -> int:
        raw = (path / name).read_text(encoding="ascii").strip()
        if not raw.isdigit():
            raise CapabilityUnavailableError(f"invalid cgroup-v2 {name}")
        return int(raw)

    return {
        "cpu_usec": cpu["usage_usec"],
        "user_usec": cpu["user_usec"],
        "system_usec": cpu["system_usec"],
        "read_bytes": io_read,
        "write_bytes": io_write,
        "memory_current_bytes": scalar("memory.current"),
        "memory_peak_bytes": scalar("memory.peak"),
        "pids_current": scalar("pids.current"),
    }


def _proc_details(pid: int) -> dict[str, int] | None:
    """Include starttime to distinguish PID reuse; no cmdline or environment."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = raw.rsplit(") ", 1)[1].split()
        # /proc stat fields 3... are indexed from zero here.
        result = {
            "pid": pid,
            "ppid": int(fields[1]),
            "start_ticks": int(fields[19]),
            "cpu_ticks_sampled": int(fields[11]) + int(fields[12]),
            "rss_pages_sampled": int(fields[21]),
        }
        io = _counter_file(Path(f"/proc/{pid}/io"))
        result["read_bytes_sampled"] = io.get("read_bytes", 0)
        result["write_bytes_sampled"] = io.get("write_bytes", 0)
        return result
    except (OSError, IndexError, ValueError):
        return None  # PID already exited; syscall trace still records its lifetime.


def _trace_events(
    path: Path,
    pid: int,
    events: Any,
    calls: Counter[str],
    *,
    integrity: dict[str, int] | None = None,
    timing: dict[str, int] | None = None,
) -> int:
    """Reassemble strace's unfinished/resumed lines before classifying access.

    strace -ff traces one task per file. A resumed syscall has no pathname in
    its continuation; classifying it alone drops the original file access.
    Unpaired continuations are signalled as audit-incomplete, never discarded.
    """
    count = 0
    pending: tuple[str, str, str] | None = None
    malformed = 0
    terminally_interrupted = 0
    total_duration_us = 0
    with path.open("r", encoding="utf-8", errors="replace") as raw:
        for line in raw:
            terminal = _TERMINAL.fullmatch(line)
            if terminal is not None and pending is not None and terminal["signal"] is not None:
                # A verified terminal signal has no syscall return to resume.
                # Retain the entry in the sealed raw trace and count its unknown
                # outcome separately; never invent a successful file access.
                terminally_interrupted += 1
                pending = None
                continue
            match = _TRACE_LINE.match(line)
            resumed = _TRACE_RESUMED.match(line)
            if match:
                syscall = match["call"]
                if _UNFINISHED in line:
                    if pending is not None:
                        malformed += 1
                    head = line.split(_UNFINISHED, 1)[0]
                    pending = (syscall, match["stamp"], head[match.start("call") :])
                    continue
                if pending is not None:
                    # Seeing a new entry without the prior continuation is
                    # evidence of a missing/unparsable trace line.
                    malformed += 1
                    pending = None
                assembled = line[match.start("call") :]
                stamp = match["stamp"]
            elif resumed:
                syscall = resumed["call"]
                if pending is None or pending[0] != syscall:
                    malformed += 1
                    continue
                stamp = pending[1]
                assembled = pending[2] + resumed["rest"]
                pending = None
            else:
                # Signals and exit markers are not syscall completions.
                continue
            calls[syscall] += 1
            duration = _TRACE_END_TIME.search(assembled)
            if duration:
                total_duration_us += int(round(float(duration["seconds"]) * 1_000_000))
            mode: str | None = None
            if syscall in {"open", "openat", "openat2", "creat"}:
                mode = (
                    "read_write"
                    if "O_RDWR" in assembled
                    else "write"
                    if any(
                        flag in assembled for flag in ("O_WRONLY", "O_CREAT", "O_TRUNC", "O_APPEND")
                    )
                    or syscall == "creat"
                    else "read"
                )
            elif syscall in {"execve", "execveat", "fexecve"}:
                mode = "execute"
            elif syscall in {
                "read",
                "readv",
                "pread64",
                "preadv",
                "preadv2",
                "sendfile",
                "splice",
                "copy_file_range",
            }:
                mode = "read"
            elif syscall in {
                "write",
                "writev",
                "pwrite64",
                "pwritev",
                "pwritev2",
                "ftruncate",
                "fsync",
                "fdatasync",
                "fallocate",
            }:
                mode = "write"
            elif syscall in {
                "unlink",
                "unlinkat",
                "rename",
                "renameat",
                "renameat2",
                "mkdir",
                "mkdirat",
                "rmdir",
                "chmod",
                "fchmod",
                "fchmodat",
                "chown",
                "fchown",
                "fchownat",
                "link",
                "linkat",
                "symlink",
                "symlinkat",
                "truncate",
                "utimensat",
            }:
                mode = "metadata_write"
            elif syscall in {
                "stat",
                "statx",
                "lstat",
                "fstat",
                "fstatat",
                "newfstatat",
                "access",
                "faccessat",
                "readlink",
                "readlinkat",
                "getdents",
                "getdents64",
                "name_to_handle_at",
            }:
                mode = "metadata_read"
            elif syscall in {"mmap", "mmap2"}:
                if "MAP_SHARED" in assembled and "PROT_WRITE" in assembled:
                    mode = "write"
                elif "PROT_READ" in assembled or "PROT_EXEC" in assembled:
                    mode = "read"
            if mode is None:
                continue
            fd = _FD_PATH.search(assembled)
            # The first quoted string is a pathname for path-based calls, and
            # a user buffer for read/write (hence use the decoded -yy fd there).
            quoted = _STRING.findall(assembled)
            path_syscalls = {
                "open",
                "openat",
                "openat2",
                "creat",
                "execve",
                "execveat",
                "stat",
                "statx",
                "lstat",
                "fstatat",
                "newfstatat",
                "access",
                "faccessat",
                "readlink",
                "readlinkat",
                "unlink",
                "unlinkat",
                "rename",
                "renameat",
                "renameat2",
                "mkdir",
                "mkdirat",
                "rmdir",
                "chmod",
                "chown",
                "link",
                "linkat",
                "symlink",
                "symlinkat",
                "truncate",
                "utimensat",
                "name_to_handle_at",
            }
            paths: list[tuple[str, str | None]] = []
            if syscall in path_syscalls and quoted:
                # Symlink's target is only stored as text; it is not a file
                # accessed by this syscall. Audit the created link, not target.
                if syscall in {"symlink", "symlinkat"}:
                    tokens = [(1, quoted[1])] if len(quoted) >= 2 else []
                else:
                    tokens = list(enumerate(quoted[:2] if syscall in _DUAL_PATH else quoted[:1]))
                for index, token in tokens:
                    try:
                        pathname = ast.literal_eval(token)
                    except (ValueError, SyntaxError):
                        continue
                    if isinstance(pathname, str) and pathname:
                        role = (
                            ("source" if index == 0 else "destination")
                            if syscall in _DUAL_PATH
                            else ("destination" if syscall in {"symlink", "symlinkat"} else None)
                        )
                        paths.append((pathname, role))
            elif fd:
                paths = [(fd.group(1), None)]
            if not paths and fd:
                paths = [(fd.group(1), None)]
            for pathname, role in paths:
                record = {
                    "pid": pid,
                    "time": float(stamp),
                    "syscall": syscall,
                    "path": pathname[:8192],
                    "mode": mode,
                    "result_error": " = -1 " in assembled,
                }
                if role is not None:
                    record["path_role"] = role
                events.write(json.dumps(record, ensure_ascii=True, sort_keys=True) + "\n")
                count += 1
    if pending is not None:
        malformed += 1
    if integrity is not None:
        integrity["unpaired_syscalls"] = integrity.get("unpaired_syscalls", 0) + malformed
    if timing is not None:
        timing["syscall_wall_usec"] = total_duration_us
        if terminally_interrupted:
            timing["terminally_interrupted_syscalls"] = terminally_interrupted
    return count


def _reconcile_group_waits(
    tree: dict[str, Any],
    per_pid: dict[str, dict[str, int]],
    integrity: dict[str, int],
    tails: dict[int, bytes],
) -> None:
    """Remove exactly one pending-wait mismatch only after independent proof."""
    if not tree["tree_complete"]:
        return
    proved = normal_group_waits(tree["nodes"], tails)
    for node in tree["nodes"]:
        pid = node["pid"]
        counters = per_pid[str(pid)]
        if (
            pid in proved
            and counters.get("unpaired_syscalls") == 1
            and not counters.get("terminally_interrupted_syscalls")
        ):
            if integrity.get("unpaired_syscalls", 0) < 1:
                raise CapabilityUnavailableError("inconsistent pending-wait accounting")
            counters["unpaired_syscalls"] = 0
            counters["terminally_interrupted_syscalls"] = 1
            counters["group_exit_interrupted_syscalls"] = 1
            node["syscall_lifetime"] = dict(counters)
            integrity["unpaired_syscalls"] -= 1


@dataclass(frozen=True, slots=True)
class WorkerMonitorConfig:
    audit_root: Path  # outside every guest mount, operator owned (0700)
    cgroup_root: Path  # delegated, controller-enabled cgroup v2 subtree
    strace: Path  # pinned host binary, never a guest-provided executable
    cgroup_join: Path  # operator-owned native helper, no Python preexec_fn
    strace_sha256: str  # image-qualified digest, before every launch
    cgroup_join_sha256: str
    max_trace_bytes: int = _MAX_TRACE
    sample_seconds: float = 0.2
    scoped_taskstats: ScopedTaskstatsClient | None = field(default=None, repr=False, compare=False)
    scoped_launcher: Path | None = None
    monitor_shutdown_seconds: float = 3.0

    def __post_init__(self) -> None:
        _private_root(self.audit_root)
        if not (
            self.cgroup_root.is_absolute()
            and self.cgroup_root.is_dir()
            and not self.cgroup_root.is_symlink()
            and self.cgroup_root.resolve(strict=True) == self.cgroup_root
            and (self.cgroup_root / "cgroup.controllers").exists()
        ):
            raise CapabilityUnavailableError("delegated cgroup v2 root unavailable")
        for executable, expected in (
            (self.strace, self.strace_sha256),
            (self.cgroup_join, self.cgroup_join_sha256),
        ):
            if (
                not isinstance(executable, Path)
                or not executable.is_absolute()
                or not executable.is_file()
                or executable.is_symlink()
                or executable.resolve(strict=True) != executable
                or not os.access(executable, os.X_OK)
                or executable.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                or not isinstance(expected, str)
                or not re.fullmatch(r"[a-f0-9]{64}", expected)
            ):
                raise CapabilityUnavailableError("operator monitoring executable unqualified")
            # Recheck immediately before launch to reject a replaced binary.
            with executable.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise CapabilityUnavailableError(
                        "operator monitoring executable differs from image pin"
                    )
        if (
            not 1024 * 1024 <= self.max_trace_bytes <= 4 * 1024**3
            or not 0.05 <= self.sample_seconds <= 2
            or not 1 <= self.monitor_shutdown_seconds <= 60
        ):
            raise ValueError("worker monitor limits invalid")

    @classmethod
    def from_environment(
        cls, *, scoped_worker: bool = False, monitor_shutdown_seconds: float = 3.0
    ) -> WorkerMonitorConfig:
        root, cgroup, tracer, helper, tracer_sha, helper_sha = (
            os.environ.get(key)
            for key in (
                "POTBOT_OPERATOR_AUDIT_ROOT",
                "POTBOT_OPERATOR_CGROUP_ROOT",
                "POTBOT_OPERATOR_STRACE",
                "POTBOT_OPERATOR_CGROUP_JOIN",
                "POTBOT_OPERATOR_STRACE_SHA256",
                "POTBOT_OPERATOR_CGROUP_JOIN_SHA256",
            )
        )
        if not root or not cgroup or not tracer or not helper or not tracer_sha or not helper_sha:
            raise CapabilityUnavailableError(
                "operator telemetry binaries, pinned digests and roots must be configured"
            )
        launcher = os.environ.get("POTBOT_OPERATOR_SCOPED_LAUNCHER") if scoped_worker else None
        return cls(
            Path(root),
            Path(cgroup),
            Path(tracer),
            Path(helper),
            tracer_sha,
            helper_sha,
            scoped_launcher=Path(launcher) if launcher else None,
            monitor_shutdown_seconds=monitor_shutdown_seconds,
        )


_SCOPED_PROBE_PHASES = frozenset(
    {
        "monitor-config",
        "cgroup-create",
        "cgroup-readback",
        "launcher-allocation",
        "collector-probe",
        "cleanup",
    }
)


def _create_worker_cgroup(path: Path) -> None:
    # The separate accounting auditor must traverse this kernel directory even
    # when its controller uses a private umask. Audit files remain mode 0600.
    path.mkdir(mode=0o755)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fchmod(fd, 0o755)
    finally:
        os.close(fd)


def qualify_scoped_worker(endpoint: Path) -> None:
    phase = "monitor-config"
    leaf: Path | None = None
    launch: ScopedWorkerLaunch | None = None
    failure: tuple[str, BaseException] | None = None
    cleanup_failure: BaseException | None = None
    try:
        config = WorkerMonitorConfig.from_environment(scoped_worker=True)
        if config.scoped_launcher != endpoint:
            raise CapabilityUnavailableError(
                "scoped launcher environment differs from selected endpoint"
            )
        worker_id = uuid4()
        leaf = config.cgroup_root / worker_id.hex

        phase = "cgroup-create"
        _create_worker_cgroup(leaf)

        phase = "cgroup-readback"
        _cgroup_usage(leaf)

        phase = "launcher-allocation"
        launch = ScopedWorkerLaunch(endpoint, worker_id, probe=True)

        phase = "collector-probe"
        launch.confirm_probe(leaf, config.cgroup_join_sha256)
    except (CapabilityUnavailableError, OSError, ValueError) as exc:
        failure = (phase, exc)
    finally:
        if launch is not None:
            try:
                try:
                    launch.collector.close()
                finally:
                    launch.close()
            except (CapabilityUnavailableError, OSError, ValueError) as exc:
                cleanup_failure = cleanup_failure or exc
        if leaf is not None and leaf.exists():
            try:
                leaf.rmdir()
            except OSError as exc:
                cleanup_failure = cleanup_failure or exc

    if failure is not None:
        failed_phase, error = failure
        raise CapabilityUnavailableError(
            f"Scoped worker preflight failed during {failed_phase}"
        ) from error
    if cleanup_failure is not None:
        raise CapabilityUnavailableError(
            "Scoped worker preflight failed during cleanup"
        ) from cleanup_failure


def _seal_worker_trace(path: Path) -> int:
    # strace inherits the operator umask. The receipt verifier requires private
    # files, so restrict completed traces without changing the guest umask.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o022
        ):
            raise ScopeDeniedError("worker trace has unsafe custody")
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        return info.st_size
    finally:
        os.close(fd)


def _cgroup_populated(cgroup: Path) -> bool:
    # The kernel's population flag includes all descendant cgroups.
    fd = os.open(cgroup / "cgroup.events", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        raw = os.read(fd, 4097)
    finally:
        os.close(fd)
    rows = [line for line in raw.splitlines() if line.split(maxsplit=1)[:1] == [b"populated"]]
    if len(raw) > 4096 or rows not in ([b"populated 0"], [b"populated 1"]):
        raise CapabilityUnavailableError("recursive cgroup population is unavailable")
    return rows == [b"populated 1"]


def _terminate_cgroup(cgroup: Path, *, attempts: int = 40, interval: float = 0.025) -> bool:
    """Kill descendants even when the supervising parent has NOT been reaped.

    The caller must still treat an unconfirmed parent shutdown as indeterminate.
    Writing cgroup.kill is never, by itself, evidence of complete termination.
    """
    if not 1 <= attempts <= 100 or not 0 <= interval <= 1:
        raise ValueError("invalid cgroup shutdown bounds")
    if not _cgroup_populated(cgroup):
        return True
    kill = os.open(cgroup / "cgroup.kill", os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.write(kill, b"1\n")
    finally:
        os.close(kill)
    for _ in range(attempts):
        if not _cgroup_populated(cgroup):
            return True
        time.sleep(interval)
    return False


def _wait_for_scoped_trace_shutdown(
    cgroup: Path, collector: TaskstatsExitStream | ScopedTaskstatsClient
) -> None:
    """Let the owned launcher stop tracees before any whole-cgroup fallback."""
    deadline = time.monotonic() + 5
    while _cgroup_populated(cgroup) and collector.healthy:
        if time.monotonic() >= deadline:
            return
        time.sleep(0.01)


class WorkerMonitorSession:
    """One process tree: host-owned cgroup + secure trace files + live snapshot."""

    def __init__(
        self,
        config: WorkerMonitorConfig,
        workspace_id: UUID,
        agent_id: UUID,
        image_identity: str,
        *,
        identity_kind: str = "principal",
        run_id: UUID | None = None,
    ) -> None:
        if identity_kind not in {"agent", "principal"} or (
            run_id is not None and not isinstance(run_id, UUID)
        ):
            raise ScopeDeniedError("unqualified telemetry attribution or run identity")
        self.config, self.workspace_id, self.agent_id = config, workspace_id, agent_id
        self.identity_kind, self.run_id = identity_kind, run_id
        scoped = config.scoped_taskstats
        self.worker_id = scoped.worker_id if scoped is not None else uuid4()
        self.image_identity = image_identity
        self._path = config.audit_root / str(workspace_id)
        self._path.mkdir(mode=0o700, exist_ok=True)
        if self._path.is_symlink() or self._path.stat().st_mode & 0o077:
            raise ScopeDeniedError("workspace telemetry directory must be private")
        self.path = self._path / str(self.worker_id)
        self.path.mkdir(mode=0o700)
        # Index only live workers, not the unbounded history of completed runs.
        # The entire index belongs to the operator and is never guest-mounted.
        self._active_dir = (
            _private_root(self._path / ".active")
            if (self._path / ".active").exists()
            else self._path / ".active"
        )
        self._active_dir.mkdir(mode=0o700, exist_ok=True)
        _private_root(self._active_dir)
        self._active_live = self._active_dir / (str(self.worker_id) + ".json")
        self.cgroup = config.cgroup_root / self.worker_id.hex
        _create_worker_cgroup(self.cgroup)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fault: str | None = None
        self._fault_phase: str | None = None
        self._fault_errno: int | None = None
        self._fence_reason: str | None = None
        self._phase = "allocated"
        self._startup_confirmed = False
        self._browser_startup: dict[str, Any] | None = None
        self._processes: dict[str, dict[str, int]] = {}
        self._last_usage: dict[str, int] = {}
        self._last_trace_bytes = 0
        self._started_at = time.time()
        self._start_pid: int | None = None
        # Register taskstats on all CPUs BEFORE spawning the first subprocess.
        # A late collector misses short-lived children irrecoverably.
        self._kernel: TaskstatsExitStream | ScopedTaskstatsClient | None = None
        self._scoped_launch: ScopedWorkerLaunch | None = None
        self._live = self.path / "live.json"
        try:
            _cgroup_usage(self.cgroup)  # Reject unaccounted cgroup before launch.
            _safe_write(
                self.path / "identity.json",
                {
                    "schema": 1,
                    "workspace_id": str(workspace_id),
                    "agent_id": str(agent_id),
                    "worker_id": str(self.worker_id),
                    "image_identity": image_identity,
                    "identity_kind": identity_kind,
                    "run_id": str(run_id) if run_id else None,
                    "started_at": self._started_at,
                },
            )
            # The active index is durable membership, not a second heartbeat.
            # One canonical live receipt is sufficient; publishing the same
            # sample twice added a second synchronous fsync per 200ms poll.
            _safe_write(
                self._active_live,
                {
                    "schema": 2,
                    "kind": "active-worker-index",
                    "workspace_id": str(workspace_id),
                    "worker_id": str(self.worker_id),
                    "agent_id": str(agent_id),
                    "identity_kind": identity_kind,
                },
            )
        except BaseException:
            self.cgroup.rmdir()
            raise

    def command(self, argv: tuple[str, ...], *, pass_fds: tuple[int, ...] = ()) -> tuple[str, ...]:
        try:
            return self._prepare_command(argv, pass_fds=pass_fds)
        except BaseException as exc:
            # Finalization must not replace a pre-dispatch connection fault
            # with sample_collector merely because no collector was registered.
            self._record_fault(exc, self._phase)
            raise

    def _prepare_command(
        self, argv: tuple[str, ...], *, pass_fds: tuple[int, ...]
    ) -> tuple[str, ...]:
        self._phase = "prepare_executable_pins"
        # Requalify hashes at launch, not merely when the monitor was created.
        for executable, expected in (
            (self.config.strace, self.config.strace_sha256),
            (self.config.cgroup_join, self.config.cgroup_join_sha256),
        ):
            with executable.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                    raise CapabilityUnavailableError(
                        "operator executable pin changed before launch"
                    )
        if self._kernel is not None:
            raise CapabilityUnavailableError("worker taskstats registration already dispatched")
        self._phase = "prepare_cgroup"
        try:
            if _cgroup_populated(self.cgroup):
                raise CapabilityUnavailableError("worker cgroup already contains tasks")
        except OSError as exc:
            raise CapabilityUnavailableError("worker cgroup population cannot be verified") from exc
        collector: TaskstatsExitStream | ScopedTaskstatsClient
        if self.config.scoped_launcher is not None:
            self._phase = "prepare_launcher_allocation"
            self._scoped_launch = ScopedWorkerLaunch(self.config.scoped_launcher, self.worker_id)
            self._phase = "prepare_collector_registration"
            collector = self._scoped_launch.collector
            collector.open(self.cgroup)
        elif self.config.scoped_taskstats is None:
            self._phase = "prepare_collector_registration"
            collector = TaskstatsExitStream()
            collector.open()
        else:
            self._phase = "prepare_collector_registration"
            collector = self.config.scoped_taskstats
            collector.open(self.cgroup)
        self._phase = "prepare_collector_health"
        # Both collectors must be live before we return an executable command.
        if not collector.healthy:
            collector.close()
            raise CapabilityUnavailableError("taskstats exit listener failed pre-dispatch")
        self._kernel = collector
        traced = (
            str(self.config.strace),
            *_STRACE_FLAGS,
            _STRACE_PID_NAMESPACE,
            "-o",
            str(self.path / "trace"),
            "--",
            *argv,
        )
        if self._scoped_launch is not None:
            return self._scoped_launch.command(traced, pass_fds)
        return (str(self.config.cgroup_join), str(self.cgroup), "--", *traced)

    @property
    def launch_fds(self) -> tuple[int, ...]:
        return () if self._scoped_launch is None else (self._scoped_launch.channel.fileno(),)

    def _record_fault(self, error: BaseException, phase: str) -> None:
        # Keep the first typed failure; never include path names, arguments or
        # the raw exception string in the operator receipt.
        if self._fault is None:
            self._fault = type(error).__name__
            self._fault_phase = phase
            source = error if isinstance(error, OSError) else error.__cause__
            self._fault_errno = source.errno if isinstance(source, OSError) else None

    def note_browser_startup(self, receipt: dict[str, Any]) -> None:
        """Record only the host-validated closed startup protocol, not browser output."""
        from potbot.tools.xpra_browser_worker import startup_receipt

        if receipt.get("status") == "ready":
            expected = startup_receipt("ready")
        elif receipt.get("status") == "failed":
            expected = startup_receipt(
                receipt["phase"], code=receipt["code"], errno=receipt["errno"]
            )
        else:
            raise ValueError("invalid browser startup status")
        if receipt != expected:
            raise ValueError("invalid browser startup receipt")
        if self._browser_startup is None:
            self._browser_startup = dict(expected)

    def note_fence(self, reason: str) -> None:
        if (
            reason
            in {
                "guard_fenced",
                "display_lost",
                "monitor_lost",
                "operator_lost",
                "audit_lost",
                "expired",
                "indeterminate",
                "startup_failed",
                "approval_expired",
                "trace_budget_draining",
            }
            and self._fence_reason is None
        ):
            self._fence_reason = reason

    def _confirm_gui_child(self, pid: int) -> None:
        """Wait for the *guest* to join the allocated leaf and emit a real trace.

        The Popen PID is merely the operator's scoped launcher proxy. The
        kernel-registered collector already runs and the trace directory is
        operator-private. Only a populated leaf plus a nonempty owned trace
        establishes dispatch; no proxy/guest state is inferred from time alone.
        """
        deadline = time.monotonic() + _GUI_STARTUP_TIMEOUT
        pidfd = os.pidfd_open(pid)
        try:
            while time.monotonic() < deadline:
                self._phase = "startup_collector"
                if self._kernel is None or not self._kernel.healthy:
                    raise CapabilityUnavailableError("GUI startup lost its exit collector")
                self._phase = "startup_proxy"
                if select.select([pidfd], [], [], 0)[0]:
                    raise CapabilityUnavailableError(
                        "GUI launcher exited before child confirmation"
                    )
                self._phase = "startup_cgroup"
                populated = _cgroup_populated(self.cgroup)
                self._phase = "startup_trace"
                total = 0
                for trace in self.path.glob("trace.*"):
                    info = trace.lstat()
                    if (
                        not _PID.fullmatch(trace.suffix[1:])
                        or not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.getuid()
                        or info.st_nlink != 1
                        or info.st_mode & 0o022
                    ):
                        raise ScopeDeniedError("GUI startup trace custody changed")
                    total += info.st_size
                if total > self.config.max_trace_bytes:
                    raise CapabilityUnavailableError("GUI startup trace exceeded byte ceiling")
                if populated and total:
                    self._phase = "startup_recheck"
                    if (
                        self._kernel.healthy
                        and not select.select([pidfd], [], [], 0)[0]
                        and _cgroup_populated(self.cgroup)
                    ):
                        self._startup_confirmed = True
                        return
                time.sleep(0.025)
            self._phase = "startup_timeout"
            raise CapabilityUnavailableError("Audited GUI child did not confirm startup")
        finally:
            os.close(pidfd)

    def start(self, pid: int, *, confirm_child: bool = False) -> None:
        self._start_pid = pid
        try:
            self._phase = "startup_handoff"
            if self._scoped_launch is not None:
                self._scoped_launch.close()
            # Long-lived GUI sessions must never advertise "running" merely
            # because a scoped Python proxy was spawned. Wait before starting
            # the polling watchdog, but retain the already registered collector.
            if confirm_child:
                self._confirm_gui_child(pid)
                self._sample()  # Fail closed before advertising running.
                self._phase = "startup_first_sample"
                if self._last_usage["pids_current"] < 1:
                    raise CapabilityUnavailableError("Audited GUI child exited during startup")
            self._thread = threading.Thread(
                target=self._poll, name="potbot-operator-cgroup-audit", daemon=True
            )
            self._thread.start()
        except BaseException as exc:
            self._record_fault(exc, self._phase)
            raise

    @property
    def healthy(self) -> bool:
        return (
            self._fault is None
            and self._thread is not None
            and self._thread.is_alive()
            and self._kernel is not None
            and self._kernel.healthy
        )

    @property
    def trace_budget_near_limit(self) -> bool:
        """Reserve one third of the hard audit ceiling for clean shutdown."""
        return 3 * self._last_trace_bytes >= 2 * self.config.max_trace_bytes

    def _sample(self) -> None:
        self._phase = "sample_collector"
        if self._kernel is None or not self._kernel.healthy:
            raise CapabilityUnavailableError("kernel task-exit collection lost")
        self._phase = "sample_cgroup"
        self._last_usage = _cgroup_usage(self.cgroup)
        self._phase = "sample_processes"
        # In a brokered run these are host PIDs, while the trace filenames and
        # kernel records use the tracer's private PID namespace.
        tasks = (
            ()
            if self._scoped_launch
            else (self.cgroup / "cgroup.procs").read_text(encoding="ascii").splitlines()
        )
        for token in tasks:
            if not _PID.fullmatch(token):
                raise CapabilityUnavailableError("invalid cgroup process identifier")
            pid = int(token)
            sample = _proc_details(pid)
            if sample is None:
                continue
            key = f"{pid}:{sample['start_ticks']}"
            previous = self._processes.get(key)
            if previous is None:
                self._processes[key] = sample
            else:
                for label in (
                    "cpu_ticks_sampled",
                    "rss_pages_sampled",
                    "read_bytes_sampled",
                    "write_bytes_sampled",
                ):
                    previous[label] = max(previous[label], sample[label])
                previous["ppid"] = sample["ppid"]
        live = {
            "schema": 1,
            "state": "running",
            "workspace_id": str(self.workspace_id),
            "agent_id": str(self.agent_id),
            "worker_id": str(self.worker_id),
            "identity_kind": self.identity_kind,
            "pid": self._start_pid,
            "sampled_at": time.time(),
            "usage": self._last_usage,
            "observed_processes": len(self._processes),
        }
        if self._startup_confirmed:
            live["startup_confirmed"] = True
        if self._browser_startup is not None:
            live["browser_startup"] = self._browser_startup
        self._phase = "sample_live_receipt"
        _safe_write(self._live, live)
        self._phase = "sample_trace"
        total = sum(p.stat().st_size for p in self.path.glob("trace.*") if p.is_file())
        self._last_trace_bytes = total
        if total > self.config.max_trace_bytes:
            raise CapabilityUnavailableError(
                "complete syscall audit exceeds configured byte ceiling"
            )

    def _poll(self) -> None:
        try:
            while not self._stop.is_set():
                self._sample()
                self._stop.wait(self.config.sample_seconds)
        except BaseException as exc:
            self._record_fault(exc, self._phase)

    def finish(self, *, confirmed_stopped: bool) -> bool:
        lifetime: dict[str, Any] | None = None
        # Let in-flight sampling finish before shutting down its scoped dependencies.
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.config.monitor_shutdown_seconds)
            if self._thread.is_alive():
                if self._fault is None:
                    self._fault = "monitor_unresponsive"
                    self._fault_phase = self._phase
        if self._scoped_launch is not None:
            self._scoped_launch.close()
        try:
            self._phase = "finish_scoped_shutdown"
            if self._scoped_launch is not None and self._kernel is not None:
                _wait_for_scoped_trace_shutdown(self.cgroup, self._kernel)
            # The launcher preserves strace while stopping its tracees. Keep a
            # bounded whole-cgroup fallback if that shutdown cannot be confirmed.
            self._phase = "finish_cgroup_shutdown"
            if not _terminate_cgroup(self.cgroup):
                self._fault = self._fault or "descendants_not_stopped"
                confirmed_stopped = False
                raise CapabilityUnavailableError("worker cgroup shutdown unconfirmed")
            # This never upgrades a caller's unconfirmed parent shutdown.
            self._sample()
            self._phase = "finish_trace_integrity"
            traces = sorted(self.path.glob("trace.*"))
            total_size = sum(_seal_worker_trace(path) for path in traces)
            if not traces or total_size > self.config.max_trace_bytes:
                raise CapabilityUnavailableError("worker trace absent or over byte quota")
            counts: Counter[str] = Counter()
            integrity: dict[str, int] = {}
            per_pid: dict[str, dict[str, int]] = {}
            event_path = self.path / "file-events.jsonl"
            fd = os.open(event_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                event_count = 0
                for path in traces:
                    if not _PID.fullmatch(path.suffix[1:]):
                        integrity["invalid_trace_filenames"] = (
                            integrity.get("invalid_trace_filenames", 0) + 1
                        )
                        continue
                    pid = int(path.suffix[1:])
                    per_calls: Counter[str] = Counter()
                    timing: dict[str, int] = {}
                    task_integrity: dict[str, int] = {}
                    entries = _trace_events(
                        path, pid, output, per_calls, integrity=task_integrity, timing=timing
                    )
                    for key, value in task_integrity.items():
                        integrity[key] = integrity.get(key, 0) + value
                    event_count += entries
                    counts.update(per_calls)
                    per_pid[str(pid)] = {
                        "completed_syscalls": sum(per_calls.values()),
                        "file_events": entries,
                        "unpaired_syscalls": task_integrity.get("unpaired_syscalls", 0),
                        **timing,
                    }
                output.flush()
                os.fsync(output.fileno())
            # Full process relationship evidence comes from clone/fork results,
            # not /proc sampling (which misses microsecond-lived children).
            # Taskstats has been continuously registered since pre-exec and must
            # account for *every* traced PID, including unobserved short tasks.
            if self._kernel is None:
                raise CapabilityUnavailableError("kernel exit accounting was not registered")
            traced_pids = {
                int(path.suffix[1:]) for path in traces if _PID.fullmatch(path.suffix[1:])
            }
            self._phase = "finish_kernel_coverage"
            kernel_lifetime = self._kernel.coverage(traced_pids)
            # Check listener shutdown before recording audit_complete. It must
            # not be possible to publish a complete receipt after a lost exit
            # collector or a non-responsive receive thread.
            self._phase = "finish_kernel_close"
            self._kernel.close()
            self._kernel = None
            self._phase = "finish_process_tree"
            tree = process_tree(
                traces,
                sampled_processes=self._processes,
                syscall_lifetime=per_pid,
                kernel_exit=kernel_lifetime,
            )
            # Do not pardon any other unmatched syscall. Only one exact pending
            # readiness wait per independently confirmed normal thread exit.
            if tree["tree_complete"] and integrity.get("unpaired_syscalls", 0):
                tails = {
                    int(path.suffix[1:]): read_trace_tail(path)
                    for path in traces
                    if _PID.fullmatch(path.suffix[1:])
                }
                _reconcile_group_waits(tree, per_pid, integrity, tails)
            tree_index = write_process_tree(tree, self.path / "process-tree.jsonl")
            file_index = file_access_index(event_path, self.path / "file-index.jsonl")
            if not tree["tree_complete"]:
                integrity["process_tree_gaps"] = 1
            sha = hashlib.sha256()
            for path in traces:
                with path.open("rb") as stream:
                    while block := stream.read(1048576):
                        sha.update(block)
            self._last_usage = _cgroup_usage(self.cgroup)
            if any(integrity.values()):
                self._fault = self._fault or "trace_integrity_failed"
            self._phase = "finish_accounting"
            lifetime = {
                "schema": 1,
                "workspace_id": str(self.workspace_id),
                "agent_id": str(self.agent_id),
                "worker_id": str(self.worker_id),
                "started_at": self._started_at,
                "identity_kind": self.identity_kind,
                "run_id": str(self.run_id) if self.run_id else None,
                "process_tree": tree_index,
                "file_index": file_index,
                "finished_at": time.time(),
                "syscall_counts": dict(counts),
                "file_event_count": event_count,
                "file_index_completed_syscalls_only": True,
                "terminally_interrupted_syscalls": sum(
                    row.get("terminally_interrupted_syscalls", 0) for row in per_pid.values()
                ),
                "terminal_syscall_outcomes_unknown": any(
                    row.get("terminally_interrupted_syscalls", 0) for row in per_pid.values()
                ),
                "trace_sha256": sha.hexdigest(),
                "trace_integrity": integrity,
                "per_pid_syscall_lifetime_in_process_tree": True,
                "per_pid_syscall_wall_time_is_not_cpu_time": True,
                "traced_pid_count": len(traces),
                "sampled_process_count": len(self._processes),
                "per_pid_kernel_exit_accounting": True,
                "per_pid_kernel_exit_count": len(kernel_lifetime),
                "taskstats_missing_exit_events": 0,
                "sampled_pid_resources_are_lower_bounds": False,
                "cgroup_lifetime_usage_includes_tracer": True,
                "cgroup_usage": self._last_usage,
            }
        except BaseException as exc:
            self._record_fault(exc, self._phase)
        # Always deregister the global exit listener, even after a fault.
        if self._kernel is not None:
            try:
                self._kernel.close()
            except BaseException:
                self._fault = self._fault or "taskstats_close_failed"

        released = False
        if confirmed_stopped:
            try:
                if _cgroup_populated(self.cgroup):
                    raise CapabilityUnavailableError("worker cgroup is still populated")
                self.cgroup.rmdir()
                self._active_live.unlink(missing_ok=True)
                released = True
            except (OSError, CapabilityUnavailableError):
                self._fault = self._fault or "cgroup_release_unconfirmed"
        else:
            self._fault = self._fault or "supervisor_shutdown_unconfirmed"

        complete = lifetime is not None and released and self._fault is None
        state = {
            "schema": 1,
            "state": "finished" if complete else "fault",
            "workspace_id": str(self.workspace_id),
            "agent_id": str(self.agent_id),
            "worker_id": str(self.worker_id),
            "identity_kind": self.identity_kind,
            "sampled_at": time.time(),
            "usage": self._last_usage,
        }
        if self._fault is not None:
            state["fault"] = self._fault
            if self._fault_phase is not None:
                state["fault_phase"] = self._fault_phase
            if self._fault_errno is not None:
                state["fault_errno"] = self._fault_errno
        if self._fence_reason is not None:
            state["fence_reason"] = self._fence_reason
        if self._startup_confirmed:
            state["startup_confirmed"] = True
        if self._browser_startup is not None:
            state["browser_startup"] = self._browser_startup
        try:
            _safe_write(self._live, state)
            # Commit a positive receipt only after recursive cgroup release.
            if lifetime is not None:
                lifetime.update(audit_complete=complete, audit_failure=self._fault)
                _safe_write(self.path / "lifetime.json", lifetime)
        except (OSError, ScopeDeniedError, CapabilityUnavailableError):
            self._fault = self._fault or "audit_receipt_write_failed"
            return False
        return complete


def _read_active_receipt(workspace: Path, filename: Path) -> dict[str, Any]:
    """Resolve a durable v2 index to its canonical worker receipt, fail closed.

    Legacy inline v1 markers remain readable during rolling upgrades. V2 has
    no arbitrary path, no guest data, and never counts as fresh by itself.
    """
    marker = _safe_read(filename)
    if marker.get("schema") == 1:
        return marker
    fields = {"schema", "kind", "workspace_id", "worker_id", "agent_id", "identity_kind"}
    if (
        set(marker) != fields
        or marker.get("schema") != 2
        or marker.get("kind") != "active-worker-index"
        or marker.get("workspace_id") != workspace.name
        or marker.get("worker_id") != filename.stem
    ):
        raise ScopeDeniedError("invalid active worker index")
    worker = marker["worker_id"]
    try:
        if str(UUID(worker)) != worker or str(UUID(marker["agent_id"])) != marker["agent_id"]:
            raise ValueError("noncanonical worker or agent")
    except (ValueError, TypeError, AttributeError) as exc:
        raise ScopeDeniedError("invalid active worker identity") from exc
    if marker["identity_kind"] not in {"agent", "principal"}:
        raise ScopeDeniedError("invalid active worker kind")
    canonical = _private_root(workspace / worker) / "live.json"
    item = _safe_read(canonical)
    if item.get("schema") != 1 or any(
        item.get(k) != marker[k] for k in ("workspace_id", "worker_id", "agent_id", "identity_kind")
    ):
        raise ScopeDeniedError("active index no longer matches canonical receipt")
    return item


@dataclass
class _UtilisationWindow:
    """Time-weighted window averages over observed host CPU deltas."""

    samples: deque[tuple[float, float]] = field(default_factory=deque)

    def put(self, stamp: float, fraction: float) -> None:
        self.samples.append((stamp, max(0.0, min(1.0, fraction))))
        while len(self.samples) > 1 and self.samples[1][0] < stamp - 180:
            self.samples.popleft()

    def average(self, seconds: float) -> float:
        if not self.samples:
            return 0.0
        cutoff = self.samples[-1][0] - seconds
        sample = list(self.samples)
        numerator = denominator = 0.0
        for i in range(1, len(sample)):
            left, right = sample[i - 1], sample[i]
            start = max(cutoff, left[0])
            weight = max(0.0, right[0] - start)
            numerator += right[1] * weight
            denominator += weight
        return numerator / denominator if denominator else sample[-1][1]


def _cpu_stat() -> tuple[int, int]:
    cpu = Path("/proc/stat").read_text(encoding="ascii").splitlines()[0].split()
    if cpu[0] != "cpu" or len(cpu) < 9:
        raise CapabilityUnavailableError("Linux host CPU counters unavailable")
    ticks = [int(x) for x in cpu[1:]]
    total = sum(ticks)
    idle = ticks[3] + ticks[4]
    return total, total - idle


def _psi(resource: str) -> dict[str, float]:
    result: dict[str, float] = {}
    try:
        for line in Path("/proc/pressure", resource).read_text().splitlines():
            tokens = line.split()
            if tokens[0] == "some":
                for part in tokens[1:]:
                    k, sep, value = part.partition("=")
                    if k in {"avg10", "avg60", "avg300"} and sep:
                        result[k] = max(0.0, min(100.0, float(value)))
    except (OSError, ValueError, IndexError):
        pass
    return result


def _composite_load(cpu_fraction: float, pressure: dict[str, dict[str, float]]) -> float:
    """0ÃƒÆ’Ã†â€™Ãƒâ€šÃ‚Â¢ÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â€šÂ¬Ã…Â¡Ãƒâ€šÃ‚Â¬ÃƒÆ’Ã‚Â¢ÃƒÂ¢Ã¢â‚¬Å¡Ã‚Â¬Ãƒâ€¦Ã¢â‚¬Å“100% aggregate saturation from busy CPU or Linux scheduler stalls.

    PSI reports time stalled (CPU contention, memory reclaim or I/O latency).
    Use max rather than sum to avoid double-counting correlated bottlenecks.
    This is a conservative pressure indicator, not a physical capacity metric.
    """
    components = [cpu_fraction]
    for kind in ("cpu", "memory", "io"):
        components.append(pressure.get(kind, {}).get("avg10", 0.0) / 100.0)
    return max(0.0, min(1.0, max(components)))


def _mem_fraction() -> float:
    entries: dict[str, int] = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1].isdigit():
            entries[parts[0].rstrip(":")] = int(parts[1])
    total, free = entries["MemTotal"], entries["MemAvailable"]
    return max(0.0, min(1.0, 1.0 - free / total)) if total else 0.0


class OperatorTelemetryReader:
    """Read-only, workspace-scoped projection of private host samples.

    UI never receives raw traces, filenames, paths, command lines or other
    workspaces' agent IDs. Requires a provisioned operator-owned audit directory.
    """

    def __init__(self, root: Path) -> None:
        self.root = _private_root(root)
        self._mutex = threading.Lock()
        self._previous_heat_cpu: dict[str, tuple[int, int]] = {}
        self._previous_workers: dict[str, int] = {}
        self._window = _UtilisationWindow()
        self._last_host_sample = 0.0
        self._stop = threading.Event()
        self._sampler = threading.Thread(
            target=self._sample_host, daemon=True, name="potbot-host-utilisation-sampler"
        )
        self._sampler.start()

    def close(self) -> None:
        self._stop.set()
        self._sampler.join(timeout=2)

    def _sample_host(self) -> None:
        previous: tuple[int, int] | None = None
        while not self._stop.is_set():
            try:
                cpu = _cpu_stat()
                now = time.monotonic()
                with self._mutex:
                    if previous is not None:
                        total = cpu[0] - previous[0]
                        if total > 0:
                            busy = max(0, cpu[1] - previous[1]) / total
                            pressure = {name: _psi(name) for name in ("cpu", "io", "memory")}
                            self._window.put(now, _composite_load(busy, pressure))
                            self._last_host_sample = now
                previous = cpu
            except (OSError, ValueError, CapabilityUnavailableError):
                pass  # stale host readings are explicitly marked unavailable
            self._stop.wait(0.5)

    def snapshot(self, workspace_id: UUID) -> dict[str, Any]:
        if not isinstance(workspace_id, UUID):
            raise ScopeDeniedError("workspace telemetry requires trusted UUID scope")
        with self._mutex:
            now = time.monotonic()
            cpu = _cpu_stat()
            host_busy_delta = 0
            key = str(workspace_id)
            previous = self._previous_heat_cpu.get(key)
            if previous is not None:
                host_busy_delta = max(0, cpu[1] - previous[1])
            self._previous_heat_cpu[key] = cpu
            workers: list[dict[str, Any]] = []
            agent_share: dict[str, float] = {}
            workspace = self.root / str(workspace_id)
            active_keys: set[str] = set()
            index_overflow = False
            if workspace.is_dir() and not workspace.is_symlink():
                active = workspace / ".active"
                if active.is_symlink():
                    raise ScopeDeniedError("operator active worker index redirected")
                if active.is_dir():
                    _private_root(active)
                    candidates = sorted(active.glob("*.json"))
                else:
                    # Rolling upgrade compatibility; Phase 32 had no active
                    # index. Do not claim complete coverage beyond 256 files.
                    legacy = [
                        p / "live.json"
                        for p in workspace.iterdir()
                        if p.is_dir() and not p.is_symlink()
                    ]
                    candidates = legacy
                index_overflow = (
                    len(candidates) > 1024 if active.is_dir() else len(candidates) > 256
                )
                for filename in candidates[: 1024 if active.is_dir() else 256]:
                    try:
                        item = (
                            _read_active_receipt(workspace, filename)
                            if active.is_dir()
                            else _safe_read(filename)
                        )
                    except (OSError, ValueError, ScopeDeniedError):
                        continue
                    if (
                        item.get("workspace_id") != str(workspace_id)
                        or item.get("state") != "running"
                    ):
                        continue
                    if (
                        not isinstance(item.get("sampled_at"), (int, float))
                        or time.time() - item["sampled_at"] > 5
                    ):
                        continue
                    agent = item.get("agent_id")
                    if not isinstance(agent, str):
                        continue
                    try:
                        UUID(agent)
                    except ValueError:
                        continue
                    # Older/unknown observations are never falsely called agents.
                    identity_kind = item.get("identity_kind", "principal")
                    if identity_kind not in {"agent", "principal"}:
                        continue
                    usage = item.get("usage")
                    if not isinstance(usage, dict) or type(usage.get("cpu_usec")) is not int:
                        continue
                    worker_id = str(item.get("worker_id"))
                    try:
                        UUID(worker_id)
                    except ValueError:
                        continue
                    worker_key = f"{workspace_id}:{worker_id}"
                    active_keys.add(worker_key)
                    value = usage["cpu_usec"]
                    before = self._previous_workers.get(worker_key)
                    delta = max(0, value - before) if before is not None else 0
                    self._previous_workers[worker_key] = value
                    summary = {
                        "workerId": worker_id,
                        "identityKind": identity_kind,
                        "pidCount": min(4096, max(0, int(usage.get("pids_current", 0)))),
                        "memoryBytes": max(0, int(usage.get("memory_current_bytes", 0))),
                    }
                    if identity_kind == "agent":
                        summary["agentId"] = agent
                        agent_share[agent] = agent_share.get(agent, 0) + delta
                    workers.append(summary)
            for recorded in tuple(self._previous_workers):
                if recorded.startswith(str(workspace_id) + ":") and recorded not in active_keys:
                    self._previous_workers.pop(recorded, None)
            if index_overflow:
                # A partial worker index must not produce authoritative agent
                # heat percentages: hidden workers could consume arbitrary CPU.
                agent_share.clear()
            # CPU host 'busy' is summed over all logical CPUs; both counters
            # are durations. cgroup time includes only observed traced subtree.
            host_usec = host_busy_delta * 1_000_000 / os.sysconf("SC_CLK_TCK")
            agents = [
                {
                    "agentId": key,
                    "heat": round(max(0.0, min(1.0, value / host_usec)), 4)
                    if host_usec > 0
                    else 0.0,
                }
                for key, value in sorted(agent_share.items())
            ]
            return {
                "schema": 1,
                "available": bool(self._window.samples) and now - self._last_host_sample < 3.0,
                "system": {
                    "load3m": round(self._window.average(180), 4),
                    "load2s": round(self._window.average(2), 4),
                    "memoryUsed": round(_mem_fraction(), 4),
                    "pressure": {name: _psi(name) for name in ("cpu", "io", "memory")},
                    "logicalCpus": os.cpu_count() or 1,
                },
                "workers": workers,
                "agents": agents,
                "audit": {
                    "sampling": "on-demand",
                    "individualPidCpu": "sampled_lower_bound",
                    "agentAttribution": "registered_agents_only",
                    "workerIndexOverflow": index_overflow,
                    "cgroupCpuIncludesTracer": True,
                    "lifetimePidResources": "kernel_taskstats_exit",
                },
            }
