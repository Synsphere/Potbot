"""Bounded subprocess supervision through the required isolation backend."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from uuid import UUID

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, ScopeDeniedError
from potbot.tools.isolation import BubblewrapBackend, IsolationLaunch, require_isolated_launch
from potbot.tools.sandbox_environment import checked_settings, environment_fd, launcher_environment
from potbot.tools.secrets import CaptureRedactionError, CaptureRedactor, SecretMaterial
from potbot.tools.worker_telemetry import WorkerMonitorConfig, WorkerMonitorSession

Outcome = Literal[
    "completed", "nonzero_exit", "timeout", "cancelled", "infrastructure_error", "inconclusive"
]


@dataclass(frozen=True, slots=True)
class ProcessRequest:
    argv: tuple[str, ...]
    cwd: Path
    workspace_root: Path
    sandbox_root: Path
    timeout_ms: int = 60_000
    max_output_bytes: int = 1_048_576
    environment: Mapping[str, str] = field(default_factory=dict, repr=False)
    read_only_roots: tuple[Path, ...] = ()
    writable_roots: tuple[Path, ...] = ()
    stdin: bytes = field(default=b"", repr=False)
    memory_bytes: int = 4 * 1024**3
    cpu_seconds: int = 60
    max_file_bytes: int = 128 * 1024**2
    max_open_files: int = 256
    ipc_profile: Literal["none", "private-loopback-v1"] = "none"
    guest_uid: int | None = None
    guest_gid: int | None = None
    # Trusted launch identity; no model-supplied paths or PIDs are accepted.
    telemetry_workspace_id: UUID | None = None
    telemetry_agent_id: UUID | None = None
    telemetry_identity_kind: Literal["agent", "principal"] = "principal"
    telemetry_run_id: UUID | None = None
    cog_log_parent: Path | None = None
    secret_material: SecretMaterial | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.telemetry_workspace_id is None) != (self.telemetry_agent_id is None) or (
            self.telemetry_workspace_id is not None
            and (
                not isinstance(self.telemetry_workspace_id, UUID)
                or not isinstance(self.telemetry_agent_id, UUID)
            )
        ):
            raise InvalidInputError("worker audit needs paired trusted workspace and agent UUIDs")
        if (
            self.telemetry_identity_kind not in {"agent", "principal"}
            or (self.telemetry_identity_kind == "agent" and self.telemetry_workspace_id is None)
            or (
                self.telemetry_run_id is not None
                and (
                    not isinstance(self.telemetry_run_id, UUID)
                    or self.telemetry_workspace_id is None
                )
            )
        ):
            raise InvalidInputError("worker audit attribution or run binding is invalid")
        if (self.guest_uid is None) != (self.guest_gid is None):
            raise InvalidInputError("guest UID/GID must be selected together")
        if self.guest_uid is not None and (
            type(self.guest_uid) is not int
            or not 420 <= self.guest_uid <= 65533
            or self.guest_gid != 69
        ):
            raise InvalidInputError("guest identities must use agent UID >=420 and group 69")
        if self.cog_log_parent is not None and (
            not isinstance(self.cog_log_parent, Path)
            or not self.cog_log_parent.is_absolute()
            or self.guest_uid is None
            or self.telemetry_identity_kind != "agent"
        ):
            raise InvalidInputError("Cog logging requires a registered Agent launch")
        if self.ipc_profile not in {"none", "private-loopback-v1"}:
            raise InvalidInputError("Process IPC profile is not supported")
        if (
            not isinstance(self.argv, tuple)
            or not 1 <= len(self.argv) <= 256
            or any(
                not isinstance(value, str) or "\x00" in value or len(value) > 262144
                for value in self.argv
            )
            or not self.argv[0]
            or not Path(self.argv[0]).is_absolute()
        ):
            raise InvalidInputError("tool argv must be a bounded array with an absolute executable")
        for value, lower, upper in (
            (self.timeout_ms, 1, 3_600_000),
            (self.max_output_bytes, 1, 16_777_216),
            (self.memory_bytes, 16_777_216, 1024**4),
            (self.cpu_seconds, 1, 3600),
            (self.max_file_bytes, 1, 1024**4),
            (self.max_open_files, 32, 65536),
        ):
            if type(value) is not int or not lower <= value <= upper:
                raise InvalidInputError("process resource limits must be bounded positive integers")
        if not isinstance(self.stdin, bytes) or len(self.stdin) > 16_777_216:
            raise InvalidInputError("process input exceeds the supported bound")
        if any(
            not isinstance(root, Path)
            or not root.is_absolute()
            or root.parent == root
            or root.resolve() != root
            for root in (self.sandbox_root, self.workspace_root)
        ):
            raise InvalidInputError("A canonical workspace sandbox is required for every process")
        sandbox = self.sandbox_root
        workspace = self.workspace_root
        if (
            not isinstance(self.cwd, Path)
            or not self.cwd.is_absolute()
            or not self.cwd.resolve().is_relative_to(workspace)
        ):
            raise InvalidInputError("Working directory must stay inside the active workspace")
        try:
            workspace.relative_to(sandbox)
        except ValueError:
            raise InvalidInputError(
                "candidate workspace must be inside its registered sandbox"
            ) from None
        for path in (*self.read_only_roots, *self.writable_roots):
            if not isinstance(path, Path):
                raise InvalidInputError("sandbox mount roots must be Path values")
        for path in self.writable_roots:
            try:
                path.resolve().relative_to(sandbox)
            except ValueError:
                raise InvalidInputError(
                    "writable mounts must remain inside the registered sandbox"
                ) from None
        settings = checked_settings(self.environment, sandbox)
        object.__setattr__(self, "environment", MappingProxyType(settings))
        if self.secret_material is not None:
            material = self.secret_material
            if type(material) is not SecretMaterial or not material.references:
                raise InvalidInputError("A resolved tool credential is required")
            credentials = checked_settings(material.environment, sandbox, credential=True)
            if len(settings) + len(credentials) > 128:
                raise InvalidInputError("Too many sandbox environment entries")
            object.__setattr__(
                self,
                "secret_material",
                SecretMaterial(
                    MappingProxyType(credentials), material.redactor, material.references
                ),
            )

    def prepare_environment(
        self, launch: IsolationLaunch, status_fd: int, *, shared: bool
    ) -> IsolationLaunch:
        """Validate the launcher first. Only this boundary can add private settings."""
        require_isolated_launch(launch, self.argv, status_fd, shared=shared)
        if shared:
            if self.secret_material is not None:
                raise CapabilityUnavailableError("Shared tools cannot receive credential bindings")
            # Shared tools already have a fixed guest profile, including agent HOME.
            return launch
        settings = checked_settings(self.environment, self.sandbox_root)
        if self.secret_material is not None:
            settings.update(
                checked_settings(
                    self.secret_material.environment, self.sandbox_root, credential=True
                )
            )
        if not settings:
            return launch
        fd = environment_fd(settings)
        try:
            # --args is interpreted by Bubblewrap after --clearenv. Never pass
            # these values to prlimit, the monitor or the host's command line.
            cursor = -len(self.argv) - 7
            return IsolationLaunch(
                (*launch.argv[:cursor], "--args", str(fd), *launch.argv[cursor:]),
                (*launch.pass_fds, fd),
                launch.identity,
            )
        except BaseException:
            os.close(fd)
            raise

    def shared_launch_options(self, backend: BubblewrapBackend) -> dict[str, Any]:
        if self.guest_uid is None:
            return {}
        from potbot.tools.shared_workspace_isolation import SharedWorkspaceBubblewrapBackend

        if not isinstance(backend, SharedWorkspaceBubblewrapBackend):
            raise CapabilityUnavailableError("agent UID requires the qualified shared sandbox")
        options: dict[str, Any] = {"guest_uid": self.guest_uid, "guest_gid": self.guest_gid}
        if self.cog_log_parent is not None:
            options["cog_log_scope"] = (
                self.cog_log_parent,
                self.telemetry_workspace_id,
                self.telemetry_agent_id,
            )
        return options


@dataclass(frozen=True, slots=True)
class ProcessResult:
    outcome: Outcome
    exit_code: int | None
    stdout: bytes
    stderr: bytes
    elapsed_ms: int
    stdout_truncated: bool
    stderr_truncated: bool
    dispatched: bool
    isolation_identity: str | None
    error_code: str | None = None
    retryable: bool = False
    processes_stopped: bool = False


def _kill_group(process: subprocess.Popen[bytes], force: bool = False) -> None:
    # Once the direct child is reaped, do not signal a recycled process-group
    # identity. Bubblewrap's private PID namespace supplies descendant cleanup.
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        pass


class ProcessSupervisor:
    def __init__(
        self,
        backend: BubblewrapBackend | None = None,
        *,
        monitor_config: WorkerMonitorConfig | None = None,
    ) -> None:
        self.backend = backend or BubblewrapBackend()
        self.monitor_config = monitor_config

    def run(
        self,
        request: ProcessRequest,
        *,
        cancelled: Callable[[], bool] | None = None,
        redactor: CaptureRedactor | None = None,
    ) -> ProcessResult:
        started = time.monotonic()
        if request.secret_material is not None:
            if redactor is not None and redactor is not request.secret_material.redactor:
                raise InvalidInputError("The tool credential requires its approved redactor")
            redactor = request.secret_material.redactor
        redactor = redactor or CaptureRedactor()
        # Poll for operator disappearance while a guest is running. A worker
        # never treats an old positive handshake as authority after an epoch
        # change or a monitoring fault.
        health = getattr(self.backend, "operator_attachment", None)
        if health is not None:
            earlier_cancelled = cancelled

            def cancelled() -> bool:
                if not health.healthy():
                    raise CapabilityUnavailableError("Operator disappeared during execution")
                return earlier_cancelled() if earlier_cancelled is not None else False

        if not getattr(self.backend, "guest_executable", False) and (
            not Path(request.argv[0]).is_file() or not os.access(request.argv[0], os.X_OK)
        ):
            return ProcessResult(
                "infrastructure_error",
                None,
                b"",
                b"executable unavailable",
                0,
                False,
                False,
                False,
                None,
                "source_unavailable",
                processes_stopped=True,
            )
        status_read, status_write = os.pipe()
        launch = None
        process: subprocess.Popen[bytes] | None = None
        telemetry: WorkerMonitorSession | None = None
        try:
            from potbot.tools.shared_workspace_isolation import SharedWorkspaceBubblewrapBackend

            config = None
            launch_options = request.shared_launch_options(self.backend)
            if isinstance(self.backend, SharedWorkspaceBubblewrapBackend):
                config = self.monitor_config or WorkerMonitorConfig.from_environment(
                    scoped_worker=True
                )
                if config.scoped_launcher is not None:
                    launch_options["scoped_worker"] = True
            launch = self.backend.prepare(
                argv=request.argv,
                workspace_root=request.workspace_root,
                cwd=request.cwd,
                read_only_roots=request.read_only_roots,
                writable_roots=request.writable_roots,
                sandbox_root=request.sandbox_root,
                status_fd=status_write,
                memory_bytes=request.memory_bytes,
                cpu_seconds=request.cpu_seconds,
                max_file_bytes=request.max_file_bytes,
                max_open_files=request.max_open_files,
                ipc_profile=request.ipc_profile,
                **launch_options,
            )
            launch = request.prepare_environment(launch, status_write, shared=config is not None)
            if config is not None:
                assert isinstance(self.backend, SharedWorkspaceBubblewrapBackend)
                if request.telemetry_workspace_id is None or request.telemetry_agent_id is None:
                    raise CapabilityUnavailableError(
                        "unidentified sandbox worker cannot run unmonitored"
                    )
                home, audit = self.backend.runtime.home.resolve(), config.audit_root
                if (
                    audit == home
                    or audit.is_relative_to(home)
                    or home.is_relative_to(audit)
                    or config.strace.is_relative_to(home)
                    or config.cgroup_join.is_relative_to(home)
                    or config.cgroup_root.is_relative_to(home)
                ):
                    raise CapabilityUnavailableError(
                        "operator monitoring assets may not overlap sandbox home"
                    )
                telemetry = WorkerMonitorSession(
                    config,
                    request.telemetry_workspace_id,
                    request.telemetry_agent_id,
                    launch.identity,
                    identity_kind=request.telemetry_identity_kind,
                    run_id=request.telemetry_run_id,
                )
            process = subprocess.Popen(
                telemetry.command(launch.argv, pass_fds=launch.pass_fds)
                if telemetry is not None
                else launch.argv,
                cwd="/",
                env=launcher_environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                close_fds=True,
                pass_fds=(
                    *launch.pass_fds,
                    *(telemetry.launch_fds if telemetry is not None else ()),
                ),
            )
            if telemetry is not None:
                telemetry.start(process.pid)
        except (CapabilityUnavailableError, OSError, ScopeDeniedError, RuntimeError):
            if process is not None:
                _kill_group(process, force=True)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            observed_stopped = process is None or process.poll() is not None
            if telemetry is not None:
                observed_stopped = (
                    telemetry.finish(confirmed_stopped=observed_stopped) and observed_stopped
                )
            return ProcessResult(
                "infrastructure_error",
                None,
                b"",
                b"required isolation unavailable",
                int((time.monotonic() - started) * 1000),
                False,
                False,
                False,
                None,
                "capability_unavailable",
                processes_stopped=observed_stopped,
            )
        finally:
            for fd in {status_write, *(launch.pass_fds if launch is not None else ())}:
                os.close(fd)
            if process is None:
                os.close(status_read)
        assert (
            process.stdout is not None and process.stderr is not None and process.stdin is not None
        )
        stop_poll = threading.Event()
        cancel_seen = threading.Event()
        poll_failed = threading.Event()
        poll_thread: threading.Thread | None = None
        if cancelled is not None:

            def poll_cancel() -> None:
                while not stop_poll.is_set():
                    try:
                        if cancelled():
                            cancel_seen.set()
                            return
                    except Exception:
                        poll_failed.set()
                        return
                    stop_poll.wait(0.05)

            poll_thread = threading.Thread(
                target=poll_cancel, name="potbot-cancel-poll", daemon=True
            )
            poll_thread.start()
        streams = {"stdout": bytearray(), "stderr": bytearray(), "status": bytearray()}
        totals = {"stdout": 0, "stderr": 0}
        limits = {
            "stdout": request.max_output_bytes + redactor.overlap_bytes,
            "stderr": request.max_output_bytes + redactor.overlap_bytes,
            "status": 65536,
        }
        outcome: Outcome | None = None
        terminated_at: float | None = None
        input_offset = 0
        processes_stopped = False
        selector = selectors.DefaultSelector()
        handles = [process.stdout, process.stderr]
        try:
            for handle, name in ((process.stdout, "stdout"), (process.stderr, "stderr")):
                os.set_blocking(handle.fileno(), False)
                selector.register(handle, selectors.EVENT_READ, name)
            os.set_blocking(status_read, False)
            selector.register(status_read, selectors.EVENT_READ, "status")
            if request.stdin:
                os.set_blocking(process.stdin.fileno(), False)
                selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
            else:
                process.stdin.close()
            while selector.get_map() or process.poll() is None:
                now = time.monotonic()
                if outcome is None:
                    if (now - started) * 1000 >= request.timeout_ms:
                        outcome = "timeout"
                    elif cancel_seen.is_set():
                        outcome = "cancelled"
                    elif poll_failed.is_set() or (telemetry is not None and not telemetry.healthy):
                        outcome = "inconclusive"
                    if outcome is not None:
                        terminated_at = now
                        _kill_group(process)
                if terminated_at is not None and now - terminated_at >= 0.25:
                    _kill_group(process, force=True)
                if terminated_at is not None and now - terminated_at > 2:
                    break
                for key, _ in selector.select(0.025):
                    name = key.data
                    fd = key.fd
                    if name == "stdin":
                        try:
                            input_offset += os.write(
                                fd, request.stdin[input_offset : input_offset + 65536]
                            )
                        except BrokenPipeError:
                            input_offset = len(request.stdin)
                        except BlockingIOError:
                            continue
                        if input_offset >= len(request.stdin):
                            selector.unregister(key.fileobj)
                            process.stdin.close()
                        continue
                    try:
                        data = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    if name in totals:
                        totals[name] += len(data)
                    available = max(0, limits[name] - len(streams[name]))
                    streams[name].extend(data[:available])
            _kill_group(process, force=True)  # Also terminate any descendants after a normal exit.
            try:
                return_code = process.wait(timeout=2)
                processes_stopped = True
            except subprocess.TimeoutExpired:
                return_code = None
                outcome = "inconclusive"
        finally:
            stop_poll.set()
            if poll_thread is not None:
                poll_thread.join(timeout=0.1)
            _kill_group(process, force=True)
            try:
                return_code = process.wait(timeout=2)
                processes_stopped = True
            except subprocess.TimeoutExpired:
                processes_stopped = False
                return_code = None
                outcome = "inconclusive"
            selector.close()
            for handle in handles:
                handle.close()
            if not process.stdin.closed:
                process.stdin.close()
            os.close(status_read)
        statuses = []
        for line in bytes(streams["status"]).splitlines():
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    statuses.append(value)
            except (ValueError, UnicodeDecodeError):
                pass
        # Bubblewrap emits child-pid before mount setup, but emits exit-code
        # only through its command supervisor. A failed namespace/mount setup
        # must not be mistaken for an ordinary nonzero program result.
        command_started = any("exit-code" in value for value in statuses)
        dispatched = command_started or (
            outcome is not None and any("child-pid" in value for value in statuses)
        )
        error_code = None
        if outcome is None:
            if not dispatched:
                outcome = "infrastructure_error"
                error_code = "capability_unavailable"
            else:
                outcome = "completed" if return_code == 0 else "nonzero_exit"
        elif outcome in {"timeout", "cancelled"}:
            error_code = outcome
        elif outcome == "inconclusive":
            error_code = "indeterminate"
        captures: dict[str, bytes] = {}
        try:
            for name in ("stdout", "stderr"):
                captures[name] = redactor.redact_bytes(
                    bytes(streams[name]), complete=totals[name] <= len(streams[name])
                )[: request.max_output_bytes]
        except CaptureRedactionError:
            captures = {"stdout": b"", "stderr": b"capture publication policy failed"}
            outcome = "inconclusive"
            error_code = "tool_failure"
        if telemetry is not None and not telemetry.finish(confirmed_stopped=processes_stopped):
            # Never publish a successful execution receipt or release the lease
            # when cgroup termination or audit remains unconfirmed.
            outcome = "inconclusive"
            error_code = "audit_incomplete"
            processes_stopped = False
        return ProcessResult(
            outcome,
            return_code,
            captures["stdout"],
            captures["stderr"],
            int((time.monotonic() - started) * 1000),
            totals["stdout"] > request.max_output_bytes,
            totals["stderr"] > request.max_output_bytes,
            dispatched,
            launch.identity,
            error_code,
            processes_stopped=processes_stopped,
        )
