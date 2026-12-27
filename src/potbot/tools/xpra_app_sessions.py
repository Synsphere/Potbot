"""Host-admitted Xpra application sessions in one qualified workspace rootfs.

No HTTP caller can choose argv, environment, mounts, image or process identity.
The operator reads a private policy, validates the active image pin, and uses
Bubblewrap with an explicit workspace X11 Unix-socket capability. Xpra supplies
window frames and input; this service owns only application process lifetimes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from potbot.domain.errors import (
    CapabilityUnavailableError,
    DomainError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.serialization import content_hash
from potbot.tools.isolation import IsolationLaunch, _seccomp_fd, require_isolated_launch
from potbot.tools.sandbox_environment import launcher_environment

if TYPE_CHECKING:
    from potbot.tools.agent_xpra_displays import AgentXpraDisplayPool
    from potbot.tools.syn_browser_route import SynBrowserRoute
    from potbot.tools.xpra_browser_control import BrowserControlChannel

_KIND = re.compile(r"[a-z][a-z0-9-]{1,31}\Z")
_ID = re.compile(r"[0-9a-f]{32}\Z")
_GRACEFUL_EXIT_SECONDS = 8
_TERMINAL_PROBE_SECONDS = 0.1


def _terminal_shell_pids(cgroup: Path) -> list[int]:
    members = {int(pid) for pid in (cgroup / "cgroup.procs").read_text("ascii").split()}
    shells = []
    for pid in members:
        proc = Path("/proc") / str(pid)
        try:
            if (proc / "comm").read_text("ascii", errors="replace").strip() != "bash":
                continue
            status = (proc / "status").read_text("ascii", errors="replace")
            parent = re.search(r"^PPid:\s+(\d+)$", status, re.MULTILINE)
            if parent is None or int(parent[1]) not in members:
                continue
            terminal = Path("/proc") / parent[1] / "comm"
            if terminal.read_text("ascii", errors="replace").strip() == "xterm":
                shells.append(pid)
        except FileNotFoundError:
            continue  # The application may already be exiting.
    return shells


def _hang_up_terminal_shell(cgroup: Path) -> bool:
    shells = _terminal_shell_pids(cgroup)
    if len(shells) != 1:
        return False
    pid = shells[0]
    fd = os.pidfd_open(pid)
    try:
        # Recheck scope and ancestry after acquiring a stable process reference.
        if _terminal_shell_pids(cgroup) != [pid]:
            return False
        signal.pidfd_send_signal(fd, signal.SIGHUP)
        return True
    finally:
        os.close(fd)


@dataclass(frozen=True)
class AppRecipe:
    kind: str
    title: str
    argv: tuple[str, ...]

    def __post_init__(self) -> None:
        if not _KIND.fullmatch(self.kind) or not (1 <= len(self.title) <= 80):
            raise InvalidInputError("invalid operator application identity")
        if (
            not 1 <= len(self.argv) <= 24
            or not self.argv[0].startswith("/")
            or any(
                not isinstance(x, str) or not x or len(x) > 256 or "\x00" in x for x in self.argv
            )
        ):
            raise InvalidInputError("applications require bounded, pinned guest argv")
        if self.argv[0] in {"/bin/sh", "/bin/bash", "/usr/bin/env"}:
            raise ScopeDeniedError("GUI recipes must launch an explicit graphical application")


@dataclass(frozen=True)
class AppView:
    id: str
    kind: str
    title: str
    state: str
    detached: bool
    started_at: int
    exit_code: int | None

    def document(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "state": self.state,
            "detached": self.detached,
            "startedAt": self.started_at,
            "exitCode": self.exit_code,
        }


class XpraSandboxLaunchBackend:
    """Wrap an already-qualified shared-rootfs backend with ONE live Xpra grant.

    The normal sandbox IPC profile is not weakened: only this operator-created
    wrapper swaps to AF_UNIX-scoped seccomp. Its physical X11 socket is the
    current workspace's owned socket, and the guest network remains unshared.
    """

    def __init__(
        self,
        *,
        server: Any,
        backend: Any,
        ledger: Any,
        browser_gateway: Any = None,
        scoped_worker: bool = False,
    ) -> None:
        from potbot.tools.shared_workspace_isolation import SharedWorkspaceBubblewrapBackend

        if not isinstance(backend, SharedWorkspaceBubblewrapBackend):
            raise CapabilityUnavailableError(
                "Xpra applications require qualified shared-rootfs Bubblewrap"
            )
        self.server, self.backend, self.ledger = server, backend, ledger
        self.browser_gateway = browser_gateway
        self.scoped_worker = scoped_worker
        self.runtime = backend.runtime
        if (
            self.runtime.home.resolve(strict=True) != server.sandbox_root
            or server.workspace_id is None
        ):
            raise ScopeDeniedError("Xpra display does not belong to the pinned workspace")

    def prepare(
        self,
        *,
        argv: tuple[str, ...],
        status_fd: int,
        browser_egress: bool = False,
        gateway_override: Any = None,
    ) -> IsolationLaunch:
        from potbot.tools.shared_workspace_isolation import SharedWorkspaceBubblewrapBackend
        from potbot.tools.workspace_supervision import validate_runtime_pin

        assert isinstance(self.backend, SharedWorkspaceBubblewrapBackend)
        validate_runtime_pin(self.ledger, self.runtime, self.server.workspace_id)
        # Query the running display on EVERY admission, never trust a stale
        # socket file, a browser-supplied display number or caller's DISPLAY.
        env = self.server.environment()
        socket_path = self.server.socket_path
        auth = self.server.auth_file
        home = self.runtime.home.resolve(strict=True)
        if (
            not socket_path.is_socket()
            or socket_path.is_symlink()
            or not auth.is_file()
            or auth.is_symlink()
            or auth.resolve().parent != home / ".potbot" / "x11"
            or auth.stat().st_uid != os.getuid()
            or auth.stat().st_mode & 0o077
        ):
            raise ScopeDeniedError("Xpra socket or Xauthority lost its operator-owned identity")
        # /tmp is a rootfs symlink to /home/.tmp. Mount a single X socket at
        # /home/.tmp/.X11-unix/XNNN (never host /tmp or the socket directory).
        guest_socket_dir = home / ".tmp" / ".X11-unix"
        if guest_socket_dir.is_symlink():
            raise ScopeDeniedError("Xpra socket destination directory is redirected")
        guest_socket_dir.mkdir(mode=0o700, exist_ok=True)
        if not guest_socket_dir.is_dir() or guest_socket_dir.stat().st_uid != os.getuid():
            raise ScopeDeniedError("Xpra guest socket directory is not operator-owned")
        target = guest_socket_dir / socket_path.name
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ScopeDeniedError("Xpra socket target was redirected")
        fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        launch = self.backend.prepare(
            argv=argv,
            workspace_root=home,
            cwd=home,
            read_only_roots=(),
            writable_roots=(),
            sandbox_root=home,
            status_fd=status_fd,
            memory_bytes=2 * 1024**3,
            cpu_seconds=3600,
            max_file_bytes=128 * 1024**2,
            max_open_files=256,
            scoped_worker=self.scoped_worker,
        )
        from potbot.tools.browser_local_ipc import (
            BROWSER_PRIVATE_DIRS,
            BROWSER_PRIVATE_ENV,
            browser_mount_admission,
        )
        from potbot.tools.browser_memory_limits import controlled_browser_recipe

        is_browser = controlled_browser_recipe(argv)
        replacement = -1
        token_fd = -1
        try:
            args = list(launch.argv)
            if is_browser:
                args = browser_mount_admission(args, argv, home_destination="/home")
            replacement = (
                _seccomp_fd(private_browser_unix=True)
                if is_browser
                else _seccomp_fd(private_x11_unix=True)
            )
            if (
                args.count("--seccomp") != 1
                or args.count("--proc") != 1
                or len(launch.pass_fds) != 2
                or launch.pass_fds[0] == status_fd
            ):
                raise CapabilityUnavailableError(
                    "sandbox launch structure does not support Xpra IPC"
                )
            old_fd = launch.pass_fds[0]
            sec_index = args.index("--seccomp")
            if args[sec_index + 1] != str(old_fd) or args.count("--unshare-all") != 1:
                raise CapabilityUnavailableError("sandbox network or seccomp policy changed")
            args[sec_index + 1] = str(replacement)
            mount = args.index("--proc")
            args[mount:mount] = [
                *(
                    [
                        "--tmpfs",
                        "/home/.tmp",
                        "--dir",
                        "/home/.tmp/.X11-unix",
                        *BROWSER_PRIVATE_DIRS,
                    ]
                    if is_browser
                    else []
                ),
                "--ro-bind",
                str(socket_path),
                "/home/.tmp/.X11-unix/" + socket_path.name,
            ]
            gateway = gateway_override if gateway_override is not None else self.browser_gateway
            if browser_egress and gateway is not None:
                if not self.server.readonly_mode:
                    raise ScopeDeniedError("networked browsers need Xpra readonly input")
                source = gateway.path
                metadata = source.lstat()
                if (
                    source.is_symlink()
                    or not stat.S_ISSOCK(metadata.st_mode)
                    or metadata.st_uid != os.getuid()
                    or stat.S_IMODE(metadata.st_mode) != 0o600
                ):
                    raise ScopeDeniedError("CONNECT broker lost its private socket")
                guest_dir = home / ".tmp" / ".potbot-connect"
                if guest_dir.is_symlink():
                    raise ScopeDeniedError("browser CONNECT mount parent redirected")
                guest_dir.mkdir(mode=0o700, exist_ok=True)
                if not guest_dir.is_dir() or guest_dir.stat().st_uid != os.getuid():
                    raise ScopeDeniedError("browser CONNECT mount parent owner changed")
                placeholder = guest_dir / "egress.sock"
                if placeholder.is_symlink() or (placeholder.exists() and not placeholder.is_file()):
                    raise ScopeDeniedError("browser CONNECT mount target redirected")
                f = os.open(placeholder, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                os.close(f)
                mount = args.index("--proc")
                if not hasattr(os, "memfd_create"):
                    raise CapabilityUnavailableError("sealed CONNECT secret FD unavailable")
                token_fd = os.memfd_create("potbot-browser-egress", flags=os.MFD_CLOEXEC)
                os.write(token_fd, gateway.token.encode("ascii"))
                os.lseek(token_fd, 0, os.SEEK_SET)
                args[mount:mount] = [
                    *(["--dir", "/home/.tmp/.potbot-connect"] if is_browser else []),
                    "--ro-bind",
                    str(source),
                    "/home/.tmp/.potbot-connect/egress.sock",
                    "--ro-bind-data",
                    str(token_fd),
                    "/home/.tmp/.potbot-connect/token",
                ]
                pos = args.index("--chdir")
                args[pos:pos] = [
                    "--setenv",
                    "POTBOT_BROWSER_CONNECT_SOCKET",
                    "/home/.tmp/.potbot-connect/egress.sock",
                    "--setenv",
                    "POTBOT_BROWSER_CONNECT_TOKEN_FILE",
                    "/home/.tmp/.potbot-connect/token",
                ]
            chdir = args.index("--chdir")
            args[chdir:chdir] = [
                *(BROWSER_PRIVATE_ENV if is_browser else ()),
                "--setenv",
                "DISPLAY",
                env["DISPLAY"],
                "--setenv",
                "XAUTHORITY",
                "/home/.potbot/x11/Xauthority",
            ]
            identity = content_hash(
                {
                    "base": launch.identity,
                    "transport": "xpra-browser-private-unix-v1" if is_browser else "xpra-unix-v1",
                    "workspace": str(self.server.workspace_id),
                    "socket": str(socket_path),
                    "socket_inode": socket_path.stat().st_ino,
                    "authority_digest": hashlib.sha256(auth.read_bytes()).hexdigest(),
                    "browser_egress": browser_egress and gateway is not None,
                    **(
                        {
                            "browser_approval_id": gateway_override.approval_id,
                            "browser_approval_hosts": list(gateway_override.policy.hosts),
                        }
                        if gateway_override is not None
                        else {}
                    ),
                    "broker_inode": (
                        gateway.path.stat().st_ino
                        if browser_egress and gateway is not None
                        else None
                    ),
                }
            )
            os.close(old_fd)
            return IsolationLaunch(
                tuple(args),
                (replacement, status_fd) + ((token_fd,) if token_fd >= 0 else ()),
                identity,
            )
        except BaseException:
            if token_fd >= 0:
                os.close(token_fd)
            if replacement >= 0:
                os.close(replacement)
            for original in launch.pass_fds:
                if original != status_fd:
                    os.close(original)
            raise


class _App:
    def __init__(
        self, identifier: str, recipe: AppRecipe, process: subprocess.Popen[bytes], identity: str
    ) -> None:
        self.id, self.recipe, self.process, self.identity = identifier, recipe, process, identity
        self.started_at = int(time.time())
        self.detached = False
        self.indeterminate = False
        self.browser_control: BrowserControlChannel | None = None
        self.audit: Any = None
        self.audit_complete: bool | None = None
        self.agent_id: UUID | None = None
        self.owner_control = False
        # Display retirement is per application generation, not per agent ID.
        # Historical apps stay in inventory after a fresh display is admitted.
        self.agent_display_retired = False
        self.agent_cleanup_complete = False
        self.approved_gateway: Any = None
        self.authenticated_transport: Any = None

    def view(self) -> AppView:
        exit_code = self.process.poll()
        return AppView(
            self.id,
            "agent-browser" if self.agent_id is not None else self.recipe.kind,
            self.recipe.title,
            "indeterminate" if self.indeterminate else "running" if exit_code is None else "exited",
            self.detached,
            self.started_at,
            exit_code,
        )


class XpraApplicationSupervisor:
    """Operator-owned sessions; closing a Dockview pane NEVER stops a process.

    One workspace-wide lease covers all concurrently running GUI applications.
    The exclusive lease is released only when every process has actually ended.
    This conservatively fences overlapping unbrokered writes to the shared home.
    """

    def __init__(
        self,
        *,
        workspace_id: UUID,
        principal_id: UUID,
        recipes: tuple[AppRecipe, ...],
        backend: XpraSandboxLaunchBackend,
        ledger: Any,
        popen: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        ai_monitor: Any = None,
        browser_leases: Any = None,
        browser_standing: Any = None,
        browser_rpc: AbstractContextManager[SynBrowserRoute] | None = None,
        agent_displays: AgentXpraDisplayPool | None = None,
        gui_audit_factory: Callable[..., Any] | None = None,
        native_owner_operator: Any = None,
        max_apps: int = 4,
        max_age_seconds: int = 3600,
    ) -> None:
        if (
            not isinstance(workspace_id, UUID)
            or not isinstance(principal_id, UUID)
            or workspace_id != backend.server.workspace_id
            or not 1 <= max_apps <= 12
        ):
            raise ScopeDeniedError("app supervisor must have one admitted workspace and principal")
        if not recipes or len(recipes) > 12 or len({r.kind for r in recipes}) != len(recipes):
            raise InvalidInputError("app recipes must be a bounded operator allowlist")
        self.workspace_id, self.principal_id = workspace_id, principal_id
        from potbot.tools.browser_approvals import BrowserApprovalInbox

        self.browser_approvals = BrowserApprovalInbox(standing=browser_standing)
        from potbot.tools.private_signin_approvals import PrivateSignInInbox

        self.private_signin_approvals = PrivateSignInInbox(workspace_id, principal_id)
        from potbot.domain.auth import WorkspaceContext
        from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox

        self.native_owner_approvals = NativeOwnerApprovalInbox(
            WorkspaceContext(workspace_id, principal_id)
        )
        self.recipes = {r.kind: r for r in recipes}
        self.backend, self.ledger, self.popen = backend, ledger, popen
        self.ai_monitor = ai_monitor
        self.gui_audit_factory = gui_audit_factory
        self.operator_attachment = getattr(
            getattr(backend, "backend", None), "operator_attachment", None
        )
        if browser_leases is not None:
            from potbot.tools.browser_session_leases import BrowserSessionCoordinator

            if (
                not isinstance(browser_leases, BrowserSessionCoordinator)
                or browser_leases.workspace_id != workspace_id
                or browser_leases.principal_id != principal_id
            ):
                raise ScopeDeniedError("browser reservations differ from operator scope")
        self.browser_leases = browser_leases
        if agent_displays is not None:
            from potbot.tools.agent_xpra_displays import AgentXpraDisplayPool

            if (
                not isinstance(agent_displays, AgentXpraDisplayPool)
                or agent_displays.workspace_id != workspace_id
                or agent_displays.principal_id != principal_id
                or agent_displays.backend is not backend.backend
                or browser_leases is None
                or not backend.server.readonly_mode
            ):
                raise ScopeDeniedError(
                    "private displays require an attached, reserved Xpra operator"
                )
        self.agent_displays = agent_displays
        self.max_apps, self.max_age_seconds = max_apps, max_age_seconds
        self._lock = threading.RLock()
        self._apps: dict[str, _App] = {}
        self._group_ids: set[str] = set()
        self._guard: Any = None
        self._stop = threading.Event()
        from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorClient
        from potbot.tools.native_owner_viewer import NativeOwnerViewerAuthority

        if native_owner_operator is not None and (
            not isinstance(native_owner_operator, NativeOwnerOperatorClient)
            or native_owner_operator.owner != self.native_owner_approvals.owner
            or not backend.server.readonly_mode
            or not native_owner_operator.healthy()
        ):
            raise ScopeDeniedError("Native owner broker scope or health denied")
        self.native_owner_operator = native_owner_operator
        self.native_owner_viewers = native_owner_operator or NativeOwnerViewerAuthority(
            self.native_owner_approvals, healthy=self._native_owner_viewer_healthy
        )
        self._watcher = threading.Thread(
            target=self._watch, name="potbot-xpra-app-watch", daemon=True
        )
        if browser_rpc is not None and (
            browser_leases is None or "controlled-browser" not in self.recipes
        ):
            raise ScopeDeniedError("Syn browser RPC requires an exclusive browser reservation")
        self._browser_routes = ExitStack()
        self._browser_route = None
        try:
            if browser_rpc is not None:
                self._browser_route = self._browser_routes.enter_context(browser_rpc)
                if self._browser_route.workspace_id != workspace_id:
                    raise ScopeDeniedError("Syn browser route differs from the workspace")
            self._watcher.start()
        except BaseException:
            self._browser_routes.close()
            raise

    def _settle(self) -> None:
        """Called under lock. Never release lease for an unconfirmed process tree."""
        if self._guard is None:
            return
        # Finalize stopped tracees before releasing the shared workspace lease.
        for identifier in self._group_ids:
            app = self._apps[identifier]
            if app.process.poll() is not None and app.approved_gateway is not None:
                app.approved_gateway.close()
                app.approved_gateway = None
            if app.audit is None or app.audit_complete is not None or app.process.poll() is None:
                continue
            try:
                app.audit_complete = bool(app.audit.finish(confirmed_stopped=True))
            except Exception:
                app.audit_complete = False
            if not app.audit_complete:
                app.indeterminate = True
        if any(self._apps[identifier].process.poll() is None for identifier in self._group_ids):
            return
        group = tuple(self._group_ids)
        self._group_ids.clear()
        guard, self._guard = self._guard, None
        try:
            from potbot.tools.workspace_supervision import admission_digest

            guard.finish(
                evidence_sha256=admission_digest("xpra-apps-all-stopped"),
                uncertain=guard.fenced
                or any(self._apps[identifier].indeterminate for identifier in group),
            )
        except Exception:
            guard.abandon()

    def _request_app_exit(self, app: _App, cgroup: Path) -> bool:
        if app.indeterminate or not app.audit.healthy:
            return False
        deadline = time.monotonic() + _GRACEFUL_EXIT_SECONDS
        if app.browser_control is not None:
            # EOF lets the browser worker close Chromium and reap its children.
            app.browser_control.close()
        elif (
            app.recipe.kind == "terminal"
            and app.recipe.argv[0] == "/usr/bin/xterm"
            and app.recipe.argv[-2:] == ("-e", "/bin/bash")
        ):
            # A scoped proxy can be alive before the cgroup contains its
            # terminal. Wait for the audited shell within the same exit budget.
            while app.process.poll() is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not app.audit.healthy:
                    return False
                try:
                    if _hang_up_terminal_shell(cgroup):
                        break
                except ProcessLookupError:
                    pass  # The shell exited before its pidfd could be signalled.
                try:
                    app.process.wait(timeout=min(remaining, _TERMINAL_PROBE_SECONDS))
                except subprocess.TimeoutExpired:
                    continue
                return True
        else:
            return False
        app.process.wait(timeout=max(0, deadline - time.monotonic()))
        return True

    def _terminate(self, app: _App, *, graceful: bool = False) -> None:
        proc = app.process
        if app.approved_gateway is not None:
            app.approved_gateway.close()
            app.approved_gateway = None
        if graceful and proc.poll() is None and app.audit is not None:
            cgroup = app.audit.scoped_cgroup
            if cgroup is not None:
                try:
                    self._request_app_exit(app, cgroup)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
                if proc.poll() is None:
                    # Killing the scoped proxy also cuts off the collector.
                    # Preserve the fence if a natural exit could not finish.
                    app.indeterminate = True
        if proc.poll() is not None:
            if app.browser_control is not None:
                app.browser_control.close()
            self._retire_agent_display(app)
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                app.indeterminate = True
        if app.browser_control is not None:
            app.browser_control.close()
        self._retire_agent_display(app)

    def _retire_agent_display(self, app: _App) -> None:
        """Retire only after the application process is demonstrably stopped."""
        if app.agent_id is None or self.agent_displays is None or app.agent_cleanup_complete:
            return
        if app.process.poll() is None:
            app.indeterminate = True
            return
        if app.audit is not None and app.audit_complete is None:
            try:
                app.audit_complete = bool(app.audit.finish(confirmed_stopped=True))
            except Exception:
                app.audit_complete = False
        if app.audit is not None and app.audit_complete is not True:
            app.indeterminate = True
            return
        try:
            if not app.agent_display_retired:
                # An old stopped app must never retire a replacement display.
                # The supervisor lock serializes admission and retirement.
                if any(
                    other is not app
                    and other.agent_id == app.agent_id
                    and other.process.poll() is None
                    for other in self._apps.values()
                ):
                    raise StateMismatchError("replacement agent display is still live")
                self.agent_displays.retire(app.agent_id, process_stopped=True)
                # Record this before clearing the reservation: a delayed
                # in-flight command can prevent reservation retirement.
                app.agent_display_retired = True
            if self.browser_leases is not None:
                self.browser_leases.retired(app.id, process_stopped=True)
            app.agent_cleanup_complete = True
        except Exception:
            app.indeterminate = True  # operator reconciliation required

    def _close_agent_displays(self) -> None:
        if self.agent_displays is None:
            return
        if any(a.agent_id is not None and a.process.poll() is None for a in self._apps.values()):
            raise StateMismatchError("cannot stop private Xpra displays with live workers")
        self.agent_displays.stop_all()

    @staticmethod
    def _note_browser_startup(audit: Any, receipt: dict[str, Any]) -> None:
        if audit is not None:
            try:
                audit.note_browser_startup(receipt)
            except Exception:
                # Diagnostic failure may never suppress the startup failure
                # or stop accounting; readiness was independently checked.
                pass

    def _startup_supervision_loss(self, audit: Any) -> str | None:
        """Return only a closed host-owned reason; never expose worker details."""
        if self._guard is None or self._guard.fenced:
            return "guard_fenced"
        if audit is not None and not audit.healthy:
            return "audit_lost"
        if self.ai_monitor is not None and not self.ai_monitor.is_healthy():
            return "monitor_lost"
        if self.operator_attachment is not None and not self.operator_attachment.healthy():
            return "operator_lost"
        return None

    @staticmethod
    def _note_audit_fence(audit: Any, reason: str) -> None:
        if audit is not None:
            try:
                audit.note_fence(reason)
            except Exception:
                # A diagnostic failure must never prevent the fail-closed stop.
                pass

    @staticmethod
    def _browser_drain_reason(app: _App) -> str | None:
        """Choose a clean stop before the per-session scope or audit budget fails."""
        if app.recipe.kind != "controlled-browser" or app.process.poll() is not None:
            return None
        if app.approved_gateway is not None and app.approved_gateway.expired:
            return "approval_expired"
        if app.audit is not None and getattr(app.audit, "trace_budget_near_limit", False) is True:
            return "trace_budget_draining"
        return None

    def _drain_browser(self, app: _App, reason: str) -> bool:
        """Called only under a healthy shared guard and the supervisor lock.

        An expired approval or a trace headroom warning is not a lost audit.
        Retire the exact browser while the collector remains healthy. If this
        cannot be proven clean, the caller must retain the shared-group fence.
        """
        self._note_audit_fence(app.audit, reason)
        if self.browser_leases is not None:
            self.browser_leases.fence(app.id)
        try:
            self._terminate(app, graceful=True)
            self._settle()
        except Exception:
            app.indeterminate = True
            return False
        clean = (
            app.process.poll() is not None
            and not app.indeterminate
            and (app.audit is None or app.audit_complete is True)
        )
        if clean and self.browser_leases is not None:
            try:
                self.browser_leases.retired(app.id, process_stopped=True)
            except StateMismatchError:
                # A command still unwinding retains its fenced reservation.
                # Never clear it or allow replay on an ended browser.
                pass
        if not clean:
            app.indeterminate = True
        return clean

    def _watch(self) -> None:
        while not self._stop.wait(0.25):
            with self._lock:
                guard = self._guard
                if guard is None:
                    continue
                for app in self._apps.values():
                    if app.agent_id is not None and app.process.poll() is not None:
                        self._retire_agent_display(app)
                expired = any(
                    app.process.poll() is None
                    and time.time() - app.started_at > self.max_age_seconds
                    for app in self._apps.values()
                )
                try:
                    self.backend.server.environment()  # crash or lost X socket => fence GUI apps
                    if self.agent_displays is not None:
                        for app in self._apps.values():
                            if app.agent_id is not None and app.process.poll() is None:
                                self.agent_displays.environment(app.agent_id)
                    lost_display = False
                except Exception:  # a lost private-display capability is fatal
                    lost_display = True
                lost_watcher = self.ai_monitor is not None and not self.ai_monitor.is_healthy()
                lost_operator = (
                    self.operator_attachment is not None and not self.operator_attachment.healthy()
                )
                lost_audit = any(
                    a.audit is not None and a.process.poll() is None and not a.audit.healthy
                    for a in self._apps.values()
                )
                reasons = (
                    (guard.fenced, "guard_fenced"),
                    (lost_display, "display_lost"),
                    (lost_watcher, "monitor_lost"),
                    (lost_operator, "operator_lost"),
                    (lost_audit, "audit_lost"),
                    (expired, "expired"),
                    (
                        any(
                            a.indeterminate and a.process.poll() is None
                            for a in self._apps.values()
                        ),
                        "indeterminate",
                    ),
                )
                reason = next((label for failed, label in reasons if failed), None)
                if reason is None:
                    for app in tuple(self._apps.values()):
                        drain_reason = self._browser_drain_reason(app)
                        if drain_reason is None:
                            continue
                        if not self._drain_browser(app, drain_reason):
                            # The workspace is still shared. We cannot claim
                            # isolation after an incomplete stop or lost audit.
                            reason, lost_audit = "audit_lost", True
                            break
                        if self._guard is None:
                            break
                if reason is not None:
                    for identifier in tuple(self._group_ids):
                        app = self._apps[identifier]
                        if app.process.poll() is None:
                            self._note_audit_fence(app.audit, reason)
                        if (
                            guard.fenced
                            or lost_display
                            or lost_watcher
                            or lost_operator
                            or lost_audit
                        ):
                            app.indeterminate = True
                        if (
                            (lost_operator or lost_audit)
                            and self.browser_leases is not None
                            and app.recipe.kind == "controlled-browser"
                        ):
                            self.browser_leases.fence(app.id)
                        self._terminate(app)
                self._settle()

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            self._settle()
            return [
                app.view().document()
                for app in sorted(self._apps.values(), key=lambda a: a.started_at)
                if app.agent_id is None
            ][-100:]

    def choices(self) -> list[dict[str, str]]:
        return [{"kind": r.kind, "title": r.title} for r in self.recipes.values()]

    def list_browser_approvals(self) -> list[dict[str, Any]]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        return self.browser_approvals.list()

    def _native_owner_viewer_healthy(self) -> bool:
        try:
            if self.operator_attachment is not None:
                self.operator_attachment.require_healthy()
            return not self._stop.is_set()
        except DomainError:
            return False

    def list_native_owner_approvals(self) -> list[dict[str, Any]]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        if self._stop.is_set():
            raise ScopeDeniedError("Browser supervisor is stopping")
        remote = getattr(self, "native_owner_operator", None)
        if remote is not None:
            return remote.list()
        return self.native_owner_approvals.list(self.native_owner_approvals.owner)

    def decide_native_owner_approval(
        self,
        identifier: str,
        revision: int,
        scope_sha256: str,
        decision: str,
        *,
        issued: int | None = None,
        proof: str | None = None,
    ) -> dict[str, Any]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        if self._stop.is_set():
            raise ScopeDeniedError("Browser supervisor is stopping")
        remote = getattr(self, "native_owner_operator", None)
        if remote is not None:
            if type(issued) is not int or type(proof) is not str:
                raise ScopeDeniedError("Native owner broker requires original host proof")
            return remote.decide(
                identifier, revision, scope_sha256, decision, issued=issued, proof=proof
            )
        return self.native_owner_approvals.decide(
            self.native_owner_approvals.owner,
            identifier,
            revision,
            scope_sha256,
            decision,
        )

    def prepare_native_owner_approval(
        self, scope: Any, url: str, *, issued: int, proof: str
    ) -> dict[str, Any]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        remote = getattr(self, "native_owner_operator", None)
        if self._stop.is_set() or remote is None or not remote.healthy():
            raise ScopeDeniedError("Qualified native owner broker unavailable")
        return remote.prepare(scope, url, issued=issued, proof=proof)

    def list_private_signin_approvals(self) -> list[dict]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        return self.private_signin_approvals.list()

    def list_standing_browser_approvals(self) -> list[dict[str, Any]]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        return self.browser_approvals.standing()

    def decide_browser_approval(
        self, identifier: str, revision: int, decision: str
    ) -> dict[str, Any]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        if decision in {"signin_approve", "signin_decline", "signin_revoke"}:
            return self.private_signin_approvals.decide(identifier, revision, decision)
        if decision == "revoke":
            return self.browser_approvals.revoke(identifier, revision)
        row = self.browser_approvals.decide(identifier, revision, decision)
        if decision == "decline":
            return row.public()
        return self._launch_browser_approval(row)

    def _launch_browser_approval(self, row: Any) -> dict[str, Any]:
        from potbot.tools.approved_browser_gateway import ApprovedBrowserGateway

        gateway = None
        try:
            if self._stop.is_set():
                raise ScopeDeniedError("Browser supervisor is stopping")
            gateway = ApprovedBrowserGateway(row.host, row.id)
            gateway.start()
            session = self.start("controlled-browser", approved_gateway=gateway)
            return self.browser_approvals.finish(row, session["id"])
        except BaseException:
            if gateway is not None:
                gateway.close()
            self.browser_approvals.finish(row, None)
            raise

    def _auto_launch_browser_approval(self, row: Any) -> None:
        try:
            self._launch_browser_approval(row)
        except Exception:
            # The exact claimed request is terminal/indeterminate. Never replay.
            return

    def start(
        self,
        kind: str,
        *,
        agent_id: UUID | None = None,
        approved_gateway: Any = None,
        owner_control: bool = False,
    ) -> dict[str, Any]:
        if type(owner_control) is not bool or (
            owner_control
            and (agent_id is None or approved_gateway is None or kind != "controlled-browser")
        ):
            raise ScopeDeniedError("owner control is limited to dedicated private sign-in")
        if approved_gateway is not None:
            from potbot.tools.approved_browser_gateway import ApprovedBrowserGateway

            if (
                not isinstance(approved_gateway, ApprovedBrowserGateway)
                or kind != "controlled-browser"
                or self.browser_leases is None
                or not self.backend.server.readonly_mode
                or approved_gateway.expired
            ):
                raise ScopeDeniedError(
                    "Browser approval is outside the admitted readonly operator session"
                )
        if not isinstance(kind, str) or kind not in self.recipes:
            raise ScopeDeniedError("application kind is not on the operator allowlist")
        if agent_id is not None and (
            not isinstance(agent_id, UUID)
            or kind != "controlled-browser"
            or self.agent_displays is None
        ):
            raise ScopeDeniedError(
                "agent GUI launch requires a private display and registered identity"
            )
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            if self._stop.is_set():
                raise ScopeDeniedError("Application supervisor is stopping")
            self._settle()
            for previous in self._apps.values():
                if previous.agent_id is not None and previous.process.poll() is not None:
                    self._retire_agent_display(previous)
            if agent_id is not None and any(
                a.agent_id == agent_id
                and (a.process.poll() is None or not a.agent_cleanup_complete)
                for a in self._apps.values()
            ):
                raise StateMismatchError("agent has a live or unreconciled private browser")
            if sum(a.process.poll() is None for a in self._apps.values()) >= self.max_apps:
                raise StateMismatchError("workspace application capacity reached")
            first = self._guard is None
            if first:
                from potbot.tools.workspace_supervision import (
                    WorkspaceExecutorIdentity,
                    WorkspaceLeaseGuard,
                )

                runtime = self.backend.runtime
                guard = WorkspaceLeaseGuard.exclusive_home(
                    self.ledger,
                    WorkspaceExecutorIdentity(
                        self.workspace_id, self.principal_id, runtime.image_digest
                    ),
                    operation="xpra.apps",
                    idempotency_key="xpra-" + uuid4().hex,
                )
                if os.environ.get("POTBOT_MANAGED_WSL_XPRA") == "1" and self.backend.scoped_worker:
                    from potbot.tools.xpra_lease_recovery import kernel_boot_id

                    guard.start(xpra_boot_id=kernel_boot_id())
                else:
                    guard.start()
                self._guard = guard
            if self._guard.fenced:
                raise StateMismatchError("workspace application lease has been fenced")
            write_fd = os.open(os.devnull, os.O_WRONLY)
            launch = None
            process = None
            audit = None
            browser_control: BrowserControlChannel | None = None
            session_id = uuid4()
            phase = "launch-admission"
            try:
                controlled_browser = kind == "controlled-browser"
                if controlled_browser:
                    from potbot.tools.xpra_browser_control import (
                        MAX_STARTUP_SECONDS,
                        BrowserControlChannel,
                        BrowserStartupFailure,
                    )

                    startup_deadline = time.monotonic() + MAX_STARTUP_SECONDS
                if agent_id is not None:
                    assert self.agent_displays is not None
                    phase = "private-agent-mount-admission"
                    launch = self.agent_displays.prepare(
                        agent_id,
                        argv=self.recipes[kind].argv,
                        status_fd=write_fd,
                        scoped_worker=getattr(self.backend, "scoped_worker", False) is True,
                        **({"owner_control": True} if owner_control else {}),
                        **(
                            {"gateway_override": approved_gateway}
                            if approved_gateway is not None
                            else {}
                        ),
                    )
                elif approved_gateway is not None:
                    launch = self.backend.prepare(
                        argv=self.recipes[kind].argv,
                        status_fd=write_fd,
                        browser_egress=True,
                        gateway_override=approved_gateway,
                    )
                else:
                    launch = (
                        self.backend.prepare(
                            argv=self.recipes[kind].argv, status_fd=write_fd, browser_egress=True
                        )
                        if controlled_browser
                        and getattr(self.backend, "browser_gateway", None) is not None
                        else self.backend.prepare(argv=self.recipes[kind].argv, status_fd=write_fd)
                    )
                phase = "qualified-launch-contract"
                require_isolated_launch(launch, self.recipes[kind].argv, write_fd, shared=True)
                expanded_browser_memory = (
                    controlled_browser and getattr(self.backend, "scoped_worker", False) is True
                )
                if expanded_browser_memory:
                    if self.gui_audit_factory is None:
                        raise CapabilityUnavailableError(
                            "Browser physical-memory fencing is required"
                        )
                    from potbot.tools.browser_memory_limits import browser_virtual_launch

                    launch = browser_virtual_launch(launch, self.recipes[kind].argv)
                argv = launch.argv
                launch_fds = launch.pass_fds
                phase = "gui-audit-admission"
                if self.gui_audit_factory is not None:
                    if agent_id is not None:
                        assert self.agent_displays is not None
                        # S40 already verified this identity through AgentHomeRegistry.
                        audit = self.gui_audit_factory(
                            launch.identity,
                            session_id,
                            agent_id=agent_id,
                            agent_registry=self.agent_displays.homes,
                        )
                    else:
                        audit = self.gui_audit_factory(launch.identity, session_id)
                    if expanded_browser_memory and audit.scoped_cgroup is None:
                        raise CapabilityUnavailableError(
                            "Browser needs the privileged scoped cgroup"
                        )
                    # Transfer the sandbox status FD through the scoped monitor.
                    argv = audit.command(argv, pass_fds=launch_fds)
                    launch_fds = (*launch_fds, *audit.launch_fds)
                phase = "process-dispatch"
                process = self.popen(
                    argv,
                    stdin=subprocess.PIPE if controlled_browser else subprocess.DEVNULL,
                    stdout=subprocess.PIPE if controlled_browser else subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd="/",
                    env=launcher_environment(),
                    close_fds=True,
                    pass_fds=launch_fds,
                    start_new_session=True,
                )
                if audit is not None:
                    audit.started(process.pid)
                    if not audit.healthy:
                        raise CapabilityUnavailableError(
                            "application audit unavailable after startup"
                        )
                if controlled_browser:
                    browser_control = BrowserControlChannel(process)

                    def startup_healthy() -> bool:
                        reason = self._startup_supervision_loss(audit)
                        if reason is None:
                            return True
                        # Preserve the first closed reason, before generic
                        # startup failure cleanup can hide which guard failed.
                        self._note_audit_fence(audit, reason)
                        return False

                    try:
                        receipt = browser_control.confirm_startup(
                            timeout=startup_deadline - time.monotonic(), healthy=startup_healthy
                        )
                    except BrowserStartupFailure as exc:
                        self._note_browser_startup(audit, exc.receipt)
                        raise
                    self._note_browser_startup(audit, receipt)
                # The watchdog is blocked on this supervisor lock during
                # admission. Recheck shared readiness before returning 201.
                if (
                    self._guard.fenced
                    or (audit is not None and not audit.healthy)
                    or (self.ai_monitor is not None and not self.ai_monitor.is_healthy())
                    or (
                        self.operator_attachment is not None
                        and not self.operator_attachment.healthy()
                    )
                ):
                    raise CapabilityUnavailableError(
                        "application startup lost operator supervision"
                    )
                self.backend.server.environment()
                if agent_id is not None and self.agent_displays is not None:
                    self.agent_displays.environment(agent_id)
                os.close(write_fd)
                write_fd = -1
                # Bwrap writes its small JSON status to /dev/null, not a pipe
                # whose undrained buffer could stall a long-lived process.
                if process.poll() is not None:
                    raise CapabilityUnavailableError("sandbox application exited during admission")
                app = _App(session_id.hex, self.recipes[kind], process, launch.identity)
                app.agent_id = agent_id
                app.owner_control = owner_control
                app.approved_gateway = approved_gateway
                app.audit = audit
                if controlled_browser:
                    assert browser_control is not None
                    app.browser_control = browser_control
                self._apps[app.id] = app
                self._group_ids.add(app.id)
                # Bounded operator state; live applications are never pruned.
                if len(self._apps) > 200:
                    retired = [
                        key
                        for key, old in self._apps.items()
                        if key not in self._group_ids
                        and old.process.poll() is not None
                        and (old.agent_id is None or old.agent_cleanup_complete)
                    ]
                    for key in retired[: len(self._apps) - 200]:
                        del self._apps[key]
                return app.view().document()
            except BaseException as error:
                logging.getLogger(__name__).warning(
                    "Xpra application admission failed: phase=%s exception=%s",
                    phase,
                    type(error).__name__,
                )
                if process is not None:
                    # A child that exited during admission may already have
                    # mutated the home. Preserve an uncertain receipt even if
                    # it is now stopped; never call this successful work.
                    temporary = _App(session_id.hex, self.recipes[kind], process, "")
                    temporary.agent_id = agent_id
                    temporary.owner_control = owner_control
                    temporary.audit = audit
                    temporary.browser_control = browser_control
                    self._note_audit_fence(audit, "startup_failed")
                    temporary.indeterminate = True
                    self._terminate(temporary)
                    self._apps[temporary.id] = temporary
                    self._group_ids.add(temporary.id)
                elif audit is not None:
                    audit.finish(confirmed_stopped=False)
                if process is None and agent_id is not None and self.agent_displays is not None:
                    # No worker was dispatched: release the unused Xpra session.
                    self.agent_displays.retire(agent_id, process_stopped=True)
                self._settle()
                raise
            finally:
                for fd in (write_fd, *(launch.pass_fds if launch is not None else ())):
                    if fd >= 0:
                        try:
                            os.close(fd)
                        except OSError:
                            pass

    def browser_reservation(
        self, identifier: str, action: str = "status", token: str | None = None
    ) -> dict[str, Any]:
        """Operator UI reservation boundary. Agent reservations stay on the host."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                app.recipe.kind != "controlled-browser"
                or app.process.poll() is not None
                or app.indeterminate
                or app.agent_id is not None
            ):
                raise CapabilityUnavailableError("controlled browser session unavailable")
            if self.browser_leases is None:
                if action in {"status", "acquire"}:
                    return {
                        "legacy": True,
                        "reservation": {
                            "sessionId": identifier,
                            "reserved": False,
                            "mode": "legacy",
                        },
                    }
                raise ScopeDeniedError("legacy browser does not have a reservation token")
            if action == "status":
                return {"reservation": self.browser_leases.projection(identifier)}
            if action == "acquire":
                lease = self.browser_leases.reserve(
                    identifier, owner_kind="operator", owner_id=self.principal_id
                )
            elif action == "renew" and token is not None:
                lease = self.browser_leases.renew(
                    identifier, token, owner_kind="operator", owner_id=self.principal_id
                )
            elif action == "release" and token is not None:
                self.browser_leases.release(
                    identifier, token, owner_kind="operator", owner_id=self.principal_id
                )
                return {"reservation": self.browser_leases.projection(identifier)}
            else:
                raise ScopeDeniedError("browser reservation operation is unsupported")
            if lease.owner_kind != "operator" or lease.owner_id != self.principal_id:
                raise ScopeDeniedError("operator cannot take an agent-owned reservation")
            return {"reservation": self.browser_leases.projection(identifier), "token": lease.token}

    def agent_browser_reservation(
        self,
        agent_id: UUID,
        identifier: str,
        action: str = "acquire",
        token: str | None = None,
        *,
        ttl_seconds: int = 60,
    ) -> dict[str, Any]:
        """Host-only: issue an agent lease; not reachable via the operator HTTP UI."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                not isinstance(agent_id, UUID)
                or self.browser_leases is None
                or self.agent_displays is None
                or app.agent_id != agent_id
                or app.recipe.kind != "controlled-browser"
                or app.indeterminate
                or app.process.poll() is not None
                or self._guard is None
                or self._guard.fenced
            ):
                raise ScopeDeniedError("agent cannot reserve another browser")
            self.agent_displays.environment(agent_id)
            if action == "acquire" and token is None:
                lease = self.browser_leases.reserve(
                    identifier, owner_kind="agent", owner_id=agent_id, ttl_seconds=ttl_seconds
                )
            elif action == "renew" and token is not None:
                lease = self.browser_leases.renew(
                    identifier,
                    token,
                    owner_kind="agent",
                    owner_id=agent_id,
                    ttl_seconds=ttl_seconds,
                )
            elif action == "release" and token is not None:
                self.browser_leases.release(
                    identifier, token, owner_kind="agent", owner_id=agent_id
                )
                return {"reservation": self.browser_leases.projection(identifier)}
            else:
                raise ScopeDeniedError("unsupported agent reservation action")
            return {"reservation": self.browser_leases.projection(identifier), "token": lease.token}

    def browser_command(
        self,
        identifier: str,
        command: object,
        *,
        lease_token: str | None = None,
        actor_agent_id: UUID | None = None,
    ) -> dict[str, Any]:
        return self._browser_command(
            identifier, command, lease_token=lease_token, actor_agent_id=actor_agent_id
        )

    def prepare_signin_navigation(
        self, identifier: str, url: str, *, lease_token: str, actor_agent_id: UUID
    ) -> dict[str, Any]:
        """Host-only, pre-approval, exact already brokered read-only navigation."""
        from potbot.tools.browser_https_routes import checked_target

        host, _ = checked_target(url, "GET")
        with self._lock:
            app = self._get(identifier)
            gateway = app.approved_gateway
            if (
                app.agent_id != actor_agent_id
                or app.authenticated_transport is not None
                or gateway is None
                or gateway.expired
                or gateway.policy.hosts != (host,)
            ):
                raise ScopeDeniedError("sign-in preparation requires its exact read-only broker")
        # Only this fixed command is constructed with the host-only bit.
        return self._browser_command(
            identifier,
            {"op": "navigate", "url": url, "completion": "commit"},
            lease_token=lease_token,
            actor_agent_id=actor_agent_id,
            allow_login=True,
        )

    def begin_browser_private_sign_in(
        self,
        identifier: str,
        *,
        lease_token: str,
        agent_id: UUID,
        grant: object,
        still_granted: Callable[[], bool],
        request_id: UUID | None = None,
    ) -> UUID:
        """Trusted host only: pin the live agent browser before private login."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                app.agent_id != agent_id
                or app.recipe.kind != "controlled-browser"
                or app.process.poll() is not None
                or app.indeterminate
                or app.browser_control is None
                or self._guard is None
                or self._guard.fenced
                or self._stop.is_set()
                or self.browser_leases is None
            ):
                raise ScopeDeniedError("private sign-in requires a live reserved agent browser")
            handoff = self.browser_leases.begin_private_sign_in(
                identifier,
                lease_token,
                agent_id=agent_id,
                grant=grant,
                still_granted=still_granted,
                request_id=request_id,
            )
        # Relay cleanup may need the supervisor lock. Wait outside it; the
        # coordinator already rejects all new ordinary viewers and commands.
        self.browser_leases.wait_private_views_drained(identifier, handoff)
        return handoff

    def browser_login_command(
        self,
        identifier: str,
        command: object,
        *,
        lease_token: str | None = None,
        actor_agent_id: UUID | None = None,
        private_handoff: UUID | None = None,
    ) -> dict[str, Any]:
        """Host-only call from a checked LoginGrant; never a public HTTP/Cog route."""
        from potbot.tools.xpra_browser_worker import HOST_LOGIN_COMMANDS, validate_command

        approved = validate_command(command, allow_login=True)
        if approved["op"] not in HOST_LOGIN_COMMANDS and not (
            approved == {"op": "state"} and private_handoff is not None
        ):
            raise ScopeDeniedError("host login dispatch requires the exact login command")
        if actor_agent_id is not None and private_handoff is None:
            raise ScopeDeniedError("agent login requires its private handoff reservation")
        if private_handoff is not None and (actor_agent_id is None or self.browser_leases is None):
            raise ScopeDeniedError("private handoff requires the original agent reservation")
        return self._browser_command(
            identifier,
            approved,
            lease_token=lease_token,
            actor_agent_id=actor_agent_id,
            allow_login=True,
            private_handoff=private_handoff,
        )

    def _browser_command(
        self,
        identifier: str,
        command: object,
        *,
        lease_token: str | None = None,
        actor_agent_id: UUID | None = None,
        allow_login: bool = False,
        private_handoff: UUID | None = None,
    ) -> dict[str, Any]:
        """Read/control only the Chromium belonging to an admitted app session."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                app.recipe.kind != "controlled-browser"
                or app.process.poll() is not None
                or app.indeterminate
                or self._guard is None
                or self._guard.fenced
                or app.browser_control is None
            ):
                raise ScopeDeniedError("browser operation outside admitted live session")
            if app.agent_id != actor_agent_id:
                raise ScopeDeniedError("browser belongs to a different agent or operator")
            channel = app.browser_control
            active_transport = app.authenticated_transport
        if active_transport is not None:
            approval, _, still_approved = active_transport
            try:
                transport_live = time.time() < approval.expires_unix and still_approved() is True
            except Exception:
                transport_live = False
            if not transport_live:
                # The exact approved browser is no longer authorized. Fence
                # it, including background authenticated requests; no replay.
                self.fence_browser(identifier)
                raise ScopeDeniedError("authenticated transport approval expired or revoked")
        from potbot.tools.managed_browser_egress import require_navigation_egress

        gateway = app.approved_gateway or getattr(self.backend, "browser_gateway", None)

        def require_egress() -> None:
            policy = gateway.policy if gateway is not None and not gateway.expired else None
            try:
                require_navigation_egress(command, policy)
            except ScopeDeniedError:
                if actor_agent_id is None and self.browser_leases is not None:
                    remembered = self.browser_approvals.request(identifier, command)
                    if remembered is not None:
                        threading.Thread(
                            target=self._auto_launch_browser_approval,
                            args=(remembered,),
                            daemon=True,
                            name="potbot-standing-browser",
                        ).start()
                raise

        try:
            if self.browser_leases is None:
                require_egress()
                return (
                    channel.call(command, allow_login=True)
                    if allow_login
                    else channel.call(command)
                )  # legacy operator-only profile
            if lease_token is None:
                raise ScopeDeniedError("browser requires its current exclusive reservation")
            if private_handoff is not None:
                if actor_agent_id is None or not allow_login:
                    raise ScopeDeniedError("invalid private sign-in dispatch")
                reservation = self.browser_leases.private_operation(
                    identifier, lease_token, private_handoff, agent_id=actor_agent_id
                )
            else:
                reservation = self.browser_leases.operation(
                    identifier,
                    lease_token,
                    owner_kind="agent" if actor_agent_id is not None else "operator",
                    owner_id=actor_agent_id or self.principal_id,
                )
            with reservation as lease:
                require_egress()
                if self._browser_route is None:
                    result = (
                        channel.call(command, allow_login=True)
                        if allow_login
                        else channel.call(command)
                    )
                    if private_handoff is not None:
                        self.browser_leases.require_private_inflight(lease, private_handoff)
                    return result

                def require_live() -> None:
                    if private_handoff is not None:
                        self.browser_leases.require_private_inflight(lease, private_handoff)
                    else:
                        self.browser_leases.require_inflight(lease)
                    if self.operator_attachment is not None:
                        self.operator_attachment.require_healthy()
                    with self._lock:
                        if (
                            self._stop.is_set()
                            or app.indeterminate
                            or app.process.poll() is not None
                            or self._guard is None
                            or self._guard.fenced
                        ):
                            raise StateMismatchError("Browser session ended before Syn dispatch")

                def execute(delivered: object) -> dict[str, Any]:
                    require_live()
                    if allow_login and delivered != command:
                        raise ScopeDeniedError("host login command changed in transit")
                    result = (
                        channel.call(delivered, allow_login=True)
                        if allow_login
                        else channel.call(delivered)
                    )
                    require_live()
                    return result

                result = (
                    self._browser_route.call(command, execute, allow_login=True)
                    if allow_login
                    else self._browser_route.call(command, execute)
                )
                require_live()
                return result
        except StateMismatchError:
            with self._lock:
                app.indeterminate = True
                if self.browser_leases is not None:
                    self.browser_leases.fence(identifier)
                self._terminate(app)
                self._settle()
            raise

    def probe_reserved_agent_browser(self, agent_id: UUID, identifier: str, token: str) -> None:
        """Check reachability and exact reservation without sending a Chromium command."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                app.agent_id != agent_id
                or self.browser_leases is None
                or app.recipe.kind != "controlled-browser"
                or app.indeterminate
                or app.process.poll() is not None
                or app.browser_control is None
                or self._guard is None
                or self._guard.fenced
                or self._stop.is_set()
            ):
                raise ScopeDeniedError("browser reservation is not reachable")
            with self.browser_leases.operation(
                identifier, token, owner_kind="agent", owner_id=agent_id
            ) as lease:
                self.browser_leases.require_inflight(lease)

    def fence_reserved_agent_browser(self, agent_id: UUID, identifier: str, token: str) -> None:
        """Only the exact admitted agent reservation may request a remote fence."""
        with self._lock:
            app = self._get(identifier)
            if app.agent_id != agent_id or self.browser_leases is None:
                raise ScopeDeniedError("browser fence is outside agent scope")
            self.browser_leases.require_fence_owner(identifier, token, agent_id)
            self.fence_browser(identifier)

    def fence_browser(self, identifier: str) -> None:
        """Host-only; force terminate a possibly effected browser command."""
        with self._lock:
            app = self._get(identifier)
            if app.recipe.kind != "controlled-browser":
                raise ScopeDeniedError("only browser sessions may be fenced")
            app.indeterminate = True
            if self.browser_leases is not None:
                self.browser_leases.fence(identifier)
            self._terminate(app)
            self._settle()

    # S41: host/operator display inventory, never a model browser control port.
    def agent_display_inventory(self) -> list[dict[str, Any]]:
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        if (
            self.agent_displays is None
            or self.browser_leases is None
            or not self.backend.server.readonly_mode
            or self._guard is None
            or self._guard.fenced
        ):
            return []
        with self._lock:
            sessions = []
            for app in self._apps.values():
                if (
                    app.agent_id is None
                    or app.owner_control
                    or app.recipe.kind != "controlled-browser"
                    or app.process.poll() is not None
                    or app.indeterminate
                    or not self.browser_leases.ordinary_view_allowed(app.id)
                ):
                    continue
                # A failed display-health check must not appear as a live view.
                try:
                    self.agent_displays.environment(app.agent_id)
                except (OSError, RuntimeError):
                    continue
                sessions.append(
                    {
                        "id": app.id,
                        "agentId": str(app.agent_id),
                        "title": app.recipe.title,
                        "state": "running",
                        "startedAt": app.started_at,
                        "viewOnly": True,
                    }
                )
            return sessions[-12:]

    def agent_stream_socket(self, agent_id: UUID, identifier: str) -> Path:
        if (
            not isinstance(agent_id, UUID)
            or self.agent_displays is None
            or self.browser_leases is None
        ):
            raise ScopeDeniedError("agent Xpra stream not configured")
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if (
                app.agent_id != agent_id
                or app.owner_control
                or app.recipe.kind != "controlled-browser"
                or app.indeterminate
                or app.process.poll() is not None
                or self._guard is None
                or self._guard.fenced
                or not self.browser_leases.ordinary_view_allowed(identifier)
            ):
                raise ScopeDeniedError("agent display/session binding is not live")
            return self.agent_displays.protocol_socket(agent_id)

    def private_agent_stream_socket(
        self,
        agent_id: UUID,
        identifier: str,
        *,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
    ) -> tuple[Path, str]:
        """Host-only private view binding, same display, fresh origin readback."""
        from potbot.controller.browser_login import exact_origin

        if (
            principal_id != self.principal_id
            or self.browser_leases is None
            or self.agent_displays is None
        ):
            raise ScopeDeniedError("private Xpra view requires owning operator")
        raw = self.browser_login_command(
            identifier,
            {"op": "state"},
            lease_token=lease_token,
            actor_agent_id=agent_id,
            private_handoff=handoff,
        )
        if not isinstance(raw.get("url"), str):
            raise ScopeDeniedError("private Xpra view origin unavailable")
        origin = exact_origin(raw["url"], document=True)
        with self._lock:
            app = self._get(identifier)
            if (
                app.agent_id != agent_id
                or app.process.poll() is not None
                or app.indeterminate
                or self._guard is None
                or self._guard.fenced
                or self._stop.is_set()
                or not self.browser_leases.private_sign_in_allowed(
                    identifier, handoff, principal_id=principal_id, current_origin=origin
                )
            ):
                raise ScopeDeniedError("private Xpra view authority changed")
            socket = (
                self.agent_displays.protocol_socket(agent_id, owner_control=True)
                if app.owner_control
                else self.agent_displays.protocol_socket(agent_id)
            )
            return socket, origin

    def private_native_control(self, agent_id: UUID, identifier: str, **scope: Any) -> bool:
        """Only the owning, live private handoff can return an interactive ticket."""
        with self._lock:
            app = self._get(identifier)
            if not app.owner_control:
                return False
            grant = app.authenticated_transport
            if (
                app.agent_id != agent_id
                or grant is None
                or scope.get("principal_id") != self.principal_id
                or grant[1] != scope.get("handoff")
                or not self.browser_leases.private_sign_in_allowed(
                    identifier,
                    grant[1],
                    principal_id=self.principal_id,
                    current_origin=grant[0].login.origin,
                )
            ):
                raise ScopeDeniedError("native owner control outside approved handoff")
            return True

    def private_native_stream_socket(
        self,
        agent_id: UUID,
        identifier: str,
        viewer: UUID,
        *,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
    ) -> Path:
        """Live native owner stream, independent of CDP during browser dialogs."""
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            active = app.authenticated_transport
            if (
                not app.owner_control
                or app.agent_id != agent_id
                or app.indeterminate
                or app.process.poll() is not None
                or self._guard is None
                or self._guard.fenced
                or self._stop.is_set()
                or active is None
                or active[1] != handoff
                or self.agent_displays is None
                or self.browser_leases is None
                or not self.browser_leases.private_view_live(
                    identifier,
                    handoff,
                    viewer,
                    principal_id=principal_id,
                    current_origin=active[0].login.origin,
                )
            ):
                raise ScopeDeniedError("native owner window no longer admitted")
            return self.agent_displays.protocol_socket(agent_id, owner_control=True)

    def activate_browser_authenticated_transport(
        self,
        identifier: str,
        *,
        agent_id: UUID,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
        approval: object,
        still_approved: Callable[[], bool],
    ) -> None:
        """Owner-only explicit network authority, not a standing host approval."""
        from potbot.controller.browser_login import AuthenticatedTransportGrant

        if (
            not isinstance(approval, AuthenticatedTransportGrant)
            or principal_id != self.principal_id
            or approval.login.session != identifier
            or approval.login.actor.workspace_id != self.workspace_id
            or approval.login.actor.principal_id != self.principal_id
            or not callable(still_approved)
            or still_approved() is not True
        ):
            raise ScopeDeniedError("authenticated transport approval unavailable")
        _, origin = self.private_agent_stream_socket(
            agent_id,
            identifier,
            lease_token=lease_token,
            handoff=handoff,
            principal_id=principal_id,
        )
        if origin != approval.login.origin or time.time() >= approval.expires_unix:
            raise ScopeDeniedError("authenticated transport origin or expiry mismatch")
        with self._lock:
            app = self._get(identifier)
            gateway = app.approved_gateway or getattr(self.agent_displays, "browser_gateway", None)
        if (
            gateway is None
            or getattr(gateway, "expired", False)
            or (origin.removeprefix("https://") not in gateway.policy.hosts)
        ):
            raise ScopeDeniedError("authenticated transport lacks admitted CONNECT destination")
        with self._lock:
            app = self._get(identifier)
            if app.authenticated_transport is not None or app.browser_control is None:
                raise ScopeDeniedError("authenticated transport already selected or unavailable")
            channel = app.browser_control
        sent = False
        try:
            with self.browser_leases.private_operation(
                identifier, lease_token, handoff, agent_id=agent_id
            ) as lease:
                self.browser_leases.require_private_grant(lease, handoff, approval.login)
                if still_approved() is not True:
                    raise ScopeDeniedError("authenticated transport approval revoked")
                if approval.identity_provider:
                    from potbot.tools.approved_browser_gateway import ApprovedBrowserGateway

                    if not app.owner_control or not isinstance(gateway, ApprovedBrowserGateway):
                        raise ScopeDeniedError(
                            "identity provider requires exclusive owner-controlled gateway"
                        )
                    gateway.admit_identity_provider(
                        approval.identity_provider, approval.expires_unix
                    )
                app.authenticated_transport = (approval, handoff, still_approved)
                sent = True
                receipt = channel.call(
                    {
                        "op": "auth.transport.enable",
                        "approval": approval.approval_id.hex,
                        "origin": origin,
                        "post_paths": list(approval.post_paths),
                        "max_posts": approval.max_posts,
                        "expires_unix": approval.expires_unix,
                        "read_after_sign_in": approval.read_after_sign_in,
                        **(
                            {"identity_provider": approval.identity_provider}
                            if approval.identity_provider
                            else {}
                        ),
                    },
                    allow_private_transport=True,
                )
                self.browser_leases.require_private_grant(lease, handoff, approval.login)
                if receipt != {"status": "activated"} or still_approved() is not True:
                    raise StateMismatchError("authenticated transport activation uncertain")
        except Exception:
            if approval.identity_provider and hasattr(gateway, "seal_identity_provider"):
                gateway.seal_identity_provider()
            if sent:
                self.browser_leases.fence(identifier)
                raise StateMismatchError(
                    "authenticated transport activation indeterminate"
                ) from None
            raise

    def finish_browser_authenticated_transport(
        self,
        identifier: str,
        *,
        agent_id: UUID,
        lease_token: str,
        handoff: UUID,
        verified: bool,
    ) -> None:
        """Seal form POSTs before agent resumption; retain reads only if approved."""
        with self._lock:
            app = self._get(identifier)
            active = app.authenticated_transport
            channel = app.browser_control
        if active is None:
            return
        approval, bound, still_approved = active
        if bound != handoff or channel is None or type(verified) is not bool:
            raise ScopeDeniedError("authenticated transport completion scope mismatch")
        with self.browser_leases.private_operation(
            identifier, lease_token, handoff, agent_id=agent_id
        ) as lease:
            self.browser_leases.require_private_grant(lease, handoff, approval.login)
            retain = (
                verified
                and approval.read_after_sign_in
                and (time.time() < approval.expires_unix and still_approved() is True)
            )
            try:
                if approval.identity_provider:
                    gateway = app.approved_gateway
                    if gateway is None:
                        raise ScopeDeniedError("private identity provider gateway missing")
                    gateway.seal_identity_provider()
                receipt = channel.call(
                    {
                        "op": "auth.transport.finish",
                        "approval": approval.approval_id.hex,
                        "retain_reads": retain,
                    },
                    allow_private_transport=True,
                )
                self.browser_leases.require_private_grant(lease, handoff, approval.login)
                if receipt != {"status": "read_only" if retain else "revoked"}:
                    raise StateMismatchError("authenticated transport close receipt invalid")
            except Exception:
                self.browser_leases.fence(identifier)
                raise StateMismatchError("authenticated transport closure indeterminate") from None

    def private_operator_browser_input(
        self,
        agent_id: UUID,
        identifier: str,
        viewer: UUID,
        event: object,
        *,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
    ) -> dict[str, str]:
        """Trusted operator UI only; credential events never enter Syn evidence.

        This is a distinct local pipe path for the already admitted human
        handoff. It is not callable by a Cog, public browser RPC or model.
        """
        from potbot.tools.xpra_browser_worker import HOST_PRIVATE_INPUT, validate_command

        _, origin = self.private_agent_stream_socket(
            agent_id,
            identifier,
            lease_token=lease_token,
            handoff=handoff,
            principal_id=principal_id,
        )
        command = validate_command(
            {"op": HOST_PRIVATE_INPUT, "origin": origin, "event": event},
            allow_private_input=True,
        )
        with self._lock:
            app = self._get(identifier)
            if (
                app.agent_id != agent_id
                or app.indeterminate
                or app.process.poll() is not None
                or app.browser_control is None
                or self._stop.is_set()
                or self._guard is None
                or self._guard.fenced
            ):
                raise ScopeDeniedError("private input browser is not live")
            channel = app.browser_control
        dispatched = False
        try:
            with self.browser_leases.private_input_operation(
                identifier,
                lease_token,
                handoff,
                viewer,
                agent_id=agent_id,
                principal_id=principal_id,
                current_origin=origin,
            ) as lease:
                if self.operator_attachment is not None:
                    self.operator_attachment.require_healthy()
                self.browser_leases.require_private_input_inflight(lease, handoff, viewer)
                dispatched = True
                # Never route raw operator keystrokes through the signed
                # browser Cog exchange, its journal or preview pipeline.
                result = channel.call(command, allow_private_input=True)
                self.browser_leases.require_private_input_inflight(lease, handoff, viewer)
                if result != {"status": "sent"}:
                    raise StateMismatchError("private input receipt unavailable")
                return {"status": "sent"}
        except Exception:
            if dispatched:
                # Outcome may have mutated a form; never retry.
                self.browser_leases.fence(identifier)
                raise StateMismatchError("private input outcome is indeterminate") from None
            raise

    def register_private_agent_stream(
        self,
        agent_id: UUID,
        identifier: str,
        *,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
    ) -> UUID:
        _, origin = self.private_agent_stream_socket(
            agent_id,
            identifier,
            lease_token=lease_token,
            handoff=handoff,
            principal_id=principal_id,
        )
        return self.browser_leases.open_private_view(
            identifier,
            lease_token,
            handoff,
            agent_id=agent_id,
            principal_id=principal_id,
            current_origin=origin,
        )

    def private_agent_stream_live(
        self,
        agent_id: UUID,
        identifier: str,
        viewer: UUID,
        *,
        lease_token: str,
        handoff: UUID,
        principal_id: UUID,
    ) -> bool:
        try:
            _, origin = self.private_agent_stream_socket(
                agent_id,
                identifier,
                lease_token=lease_token,
                handoff=handoff,
                principal_id=principal_id,
            )
            return self.browser_leases.private_view_live(
                identifier,
                handoff,
                viewer,
                principal_id=principal_id,
                current_origin=origin,
            )
        except (OSError, RuntimeError, ValueError, ScopeDeniedError, StateMismatchError):
            return False

    def close_private_agent_stream(self, identifier: str, handoff: UUID, viewer: UUID) -> None:
        if self.browser_leases is not None:
            self.browser_leases.close_private_view(identifier, handoff, viewer)

    def register_agent_stream(self, agent_id: UUID, identifier: str) -> UUID:
        """Host relay only; register before the actual Unix socket connection."""
        with self._lock:
            self.agent_stream_socket(agent_id, identifier)
            return self.browser_leases.open_ordinary_view(identifier)

    def agent_stream_live(self, identifier: str, viewer: UUID) -> bool:
        return self.browser_leases is not None and self.browser_leases.ordinary_view_live(
            identifier, viewer
        )

    def close_agent_stream(self, identifier: str, viewer: UUID) -> None:
        if self.browser_leases is not None:
            self.browser_leases.close_ordinary_view(identifier, viewer)

    def agent_sessions(self, agent_id: UUID) -> list[dict[str, Any]]:
        """Host-only reattachment inventory; no model or public HTTP exposure."""
        if not isinstance(agent_id, UUID) or self.agent_displays is None:
            raise ScopeDeniedError("agent session inventory requires private Xpra authority")
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            return [
                app.view().document() for app in self._apps.values() if app.agent_id == agent_id
            ][-12:]

    def terminate_agent_browser(self, agent_id: UUID, identifier: str) -> dict[str, Any]:
        """Host-only clean stop, scoped to the registered owner."""
        if not isinstance(agent_id, UUID) or self.agent_displays is None:
            raise ScopeDeniedError("agent session termination requires private Xpra authority")
        if self.operator_attachment is not None:
            self.operator_attachment.require_healthy()
        with self._lock:
            app = self._get(identifier)
            if app.agent_id != agent_id or app.recipe.kind != "controlled-browser":
                raise ScopeDeniedError("cannot stop another agent's browser")
            self._terminate(app, graceful=True)
            if app.process.poll() is None:
                app.indeterminate = True
                if self.browser_leases is not None:
                    self.browser_leases.fence(identifier)
                raise StateMismatchError("agent browser process termination is unconfirmed")
            self._settle()
            return app.view().document()

    def detach(self, identifier: str) -> dict[str, Any]:
        with self._lock:
            app = self._get(identifier)
            if app.agent_id is not None:
                raise ScopeDeniedError("agent browser requires host-scoped management")
            app.detached = True
            return app.view().document()

    def attach(self, identifier: str) -> dict[str, Any]:
        with self._lock:
            app = self._get(identifier)
            if app.agent_id is not None:
                raise ScopeDeniedError("agent browser requires host-scoped management")
            app.detached = False
            return app.view().document()

    def terminate(self, identifier: str) -> dict[str, Any]:
        with self._lock:
            app = self._get(identifier)
            if app.agent_id is not None:
                raise ScopeDeniedError("agent browser requires host-scoped management")
            self._terminate(app, graceful=True)
            self._settle()
            if self.browser_leases is not None and app.recipe.kind == "controlled-browser":
                self.browser_leases.retired(
                    identifier,
                    process_stopped=(
                        app.process.poll() is not None
                        and (app.audit is None or app.audit_complete is True)
                    ),
                )
            return app.view().document()

    def _get(self, identifier: str) -> _App:
        if (
            not isinstance(identifier, str)
            or not _ID.fullmatch(identifier)
            or identifier not in self._apps
        ):
            raise ScopeDeniedError("application does not belong to this workspace")
        return self._apps[identifier]

    def fence_owner(self) -> None:
        """Owner loss invalidates outstanding app/browser effects, even if reaped."""
        self._stop.set()
        self.native_owner_viewers.shutdown()
        with self._lock:
            for app in self._apps.values():
                if app.id in self._group_ids:
                    app.indeterminate = True
                if self.browser_leases is not None and app.recipe.kind == "controlled-browser":
                    self.browser_leases.fence(app.id)
                self._terminate(app)
            self._settle()
            self._close_agent_displays()
        if threading.current_thread() is not self._watcher:
            self._watcher.join(timeout=2)

    def shutdown(self) -> None:
        self._stop.set()
        self.native_owner_viewers.shutdown()
        self._browser_routes.close()
        with self._lock:
            for app in self._apps.values():
                self._terminate(app)
            self._settle()
            self._close_agent_displays()
        self._watcher.join(timeout=2)
        if getattr(self.backend, "browser_gateway", None) is not None:
            self.backend.browser_gateway.stop()
        if self.ai_monitor is not None:
            self.ai_monitor.stop()


def load_operator_application_policy(path: Path, server: Any) -> XpraApplicationSupervisor:
    """Load PRIVATE host-only policy with an independently pinned runtime.

    File must belong to the bridge operator and be outside workspace home and
    immutable rootfs. It is configuration, NOT an attestation; the image must
    already be qualified and pinned in the controller-owned lease ledger.
    """
    from potbot.tools.shared_workspace_isolation import (
        SharedWorkspaceBubblewrapBackend,
        SharedWorkspaceRuntime,
    )
    from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger
    from potbot.tools.workspace_supervision import validate_runtime_pin

    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_uid != os.getuid()
        or stat.S_IMODE(path.stat().st_mode) & 0o077
    ):
        raise ScopeDeniedError("Xpra application policy must be private and operator-owned")
    if path.stat().st_size > 8192:
        raise InvalidInputError("Xpra application policy is too large")

    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate application policy key")
            result[key] = value
        return result

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
        allowed = {"workspaceId", "principalId", "runtime", "ledger", "recipes"}
        optional = {
            "browserLeases",
            "strictXpraInput",
            "browserEgress",
            "agentDisplays",
            "synRpc",
            "nativeOwnerOperator",
        }
        if (
            not isinstance(data, dict)
            or not allowed <= set(data)
            or set(data) - allowed - optional
            or ("browserLeases" in data and type(data["browserLeases"]) is not bool)
        ):
            raise ValueError()
        if UUID(data["workspaceId"]) != server.workspace_id:
            raise ScopeDeniedError("application policy belongs to another workspace")
        if "strictXpraInput" in data and type(data["strictXpraInput"]) is not bool:
            raise ValueError("strictXpraInput must be a boolean")
        strict = data.get("strictXpraInput") is True
        if (
            strict != server.readonly_mode
            or (data.get("browserLeases") is True) != strict
            or (
                "browserEgress" in data
                and (not strict or not isinstance(data["browserEgress"], dict))
            )
        ):
            raise ScopeDeniedError("strict browser leases and Xpra server mode must agree")
        principal = UUID(data["principalId"])
        obj = data["runtime"]
        required = {
            "imageDigest",
            "qualificationSha256",
            "rootfs",
            "home",
            "modelStaging",
            "sharedModels",
            "sharedTools",
        }
        ai_keys = {"aiConfig", "aiPast"}
        if not isinstance(obj, dict) or (set(obj) not in (required, required | ai_keys)):
            raise ValueError()
        paths = {
            k: Path(obj[k]).resolve(strict=True)
            for k in ("rootfs", "home", "modelStaging", "sharedModels", "sharedTools")
        }
        if path.resolve().is_relative_to(paths["home"]) or path.resolve().is_relative_to(
            paths["rootfs"]
        ):
            raise ScopeDeniedError("Xpra policy must be outside guest filesystems")
        ai_config = Path(obj["aiConfig"]).resolve(strict=True) if "aiConfig" in obj else None
        ai_past = Path(obj["aiPast"]).resolve(strict=True) if "aiPast" in obj else None
        runtime = SharedWorkspaceRuntime(
            image_digest=obj["imageDigest"],
            qualification_sha256=obj["qualificationSha256"],
            rootfs=paths["rootfs"],
            home=paths["home"],
            model_staging=paths["modelStaging"],
            shared_models=paths["sharedModels"],
            shared_tools=paths["sharedTools"],
            ai_config_dir=ai_config,
            ai_history_dir=ai_past,
        )
        ledger = WorkspaceLeaseLedger(Path(data["ledger"]), workspace_home=paths["home"])
        validate_runtime_pin(ledger, runtime, server.workspace_id)
        raw = data["recipes"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 12:
            raise ValueError()
        recipes = tuple(AppRecipe(row["kind"], row["title"], tuple(row["argv"])) for row in raw)
        syn_rpc = data.get("synRpc")
        if "synRpc" in data and (
            not strict
            or not isinstance(syn_rpc, dict)
            or not any(recipe.kind == "controlled-browser" for recipe in recipes)
        ):
            raise ValueError("Syn browser RPC requires a private browser reservation policy")
        # Local operator browser control is a core Potbot capability and does
        # not depend on an unreleased SYN browser route. When synRpc is present
        # it remains independently pinned and validated for agent-facing routing.
        display_spec = data.get("agentDisplays")
        if display_spec is not None:
            if (
                not isinstance(display_spec, dict)
                or set(display_spec) != {"root", "workspaceName", "maxDisplays"}
                or not isinstance(display_spec["root"], str)
                or not Path(display_spec["root"]).is_absolute()
                or not isinstance(display_spec["workspaceName"], str)
                or not 1 <= len(display_spec["workspaceName"]) <= 80
                or type(display_spec["maxDisplays"]) is not int
                or not 1 <= display_spec["maxDisplays"] <= 12
                or not strict
                or data.get("browserLeases") is not True
                or not any(r.kind == "controlled-browser" for r in recipes)
            ):
                raise ValueError("agentDisplays requires the private readonly browser profile")
        owner_spec = data.get("nativeOwnerOperator")
        if owner_spec is not None and (
            not strict
            or type(owner_spec) is not dict
            or set(owner_spec) != {"socket"}
            or type(owner_spec["socket"]) is not str
            or not Path(owner_spec["socket"]).is_absolute()
            or any(Path(owner_spec["socket"]).is_relative_to(p) for p in paths.values())
        ):
            raise ValueError("Native owner broker requires protected host socket")
        egress_spec = data.get("browserEgress")
        if egress_spec is not None:
            if (
                not isinstance(egress_spec, dict)
                or set(egress_spec) != {"hosts", "socket"}
                or not isinstance(egress_spec["hosts"], list)
                or not all(isinstance(h, str) for h in egress_spec["hosts"])
                or not isinstance(egress_spec["socket"], str)
                or not Path(egress_spec["socket"]).is_absolute()
                or Path(egress_spec["socket"]).is_relative_to(paths["home"])
                or Path(egress_spec["socket"]).is_relative_to(paths["rootfs"])
                or not any(r.kind == "controlled-browser" for r in recipes)
            ):
                raise ValueError("invalid browser CONNECT policy")
    except (ValueError, TypeError, KeyError, OSError, json.JSONDecodeError) as exc:
        raise InvalidInputError("invalid operator application policy") from exc
    # Attach to S13's existing mount-bound owner. This process must not open
    # a second singleton /etc/ai watcher.
    backend = SharedWorkspaceBubblewrapBackend(runtime)
    if ai_config is not None or (runtime.rootfs / "etc/ai").is_dir():
        if ai_config is None or ai_past is None or backend.operator_attachment is None:
            raise CapabilityUnavailableError("managed Xpra needs the live workspace operator")
        backend.operator_attachment.require_healthy()
    gui_audit_factory = None
    if backend.operator_attachment is not None:
        from potbot.tools.gui_resource_audit import GuiAuditFactory

        gui_audit_factory = GuiAuditFactory.from_environment(
            runtime=runtime, workspace_id=server.workspace_id, principal_id=principal
        )
    elif os.environ.get("POTBOT_GUI_AUDIT_REQUIRED") == "1":
        raise CapabilityUnavailableError("GUI kernel telemetry is required but unavailable")
    server.gui_audit_factory = gui_audit_factory
    gateway = None
    if egress_spec is not None:
        from potbot.tools.browser_connect_gateway import BrowserConnectGateway, ConnectPolicy

        try:
            gateway = BrowserConnectGateway(
                Path(egress_spec["socket"]),
                policy=ConnectPolicy(tuple(egress_spec["hosts"])),
                token=secrets.token_urlsafe(32),
            )
            gateway.start()
        except BaseException:
            raise
    try:
        xbackend = XpraSandboxLaunchBackend(
            server=server,
            backend=backend,
            ledger=ledger,
            browser_gateway=gateway,
            scoped_worker=(
                gui_audit_factory is not None
                and gui_audit_factory.config.scoped_launcher is not None
            ),
        )
        from potbot.tools.browser_session_leases import BrowserSessionCoordinator

        leases = (
            BrowserSessionCoordinator(server.workspace_id, principal)
            if data.get("browserLeases") is True
            else None
        )
        pool = None
        if display_spec is not None:
            if backend.operator_attachment is None:
                raise CapabilityUnavailableError("agent Xpra requires an attached operator")
            from potbot.tools.agent_homes import AgentHomeRegistry
            from potbot.tools.agent_xpra_displays import AgentXpraDisplayPool

            pool = AgentXpraDisplayPool(
                workspace_id=server.workspace_id,
                principal_id=principal,
                operator_root=Path(display_spec["root"]),
                runtime=runtime,
                ledger=ledger,
                backend=backend,
                homes=AgentHomeRegistry(ledger, workspace_name=display_spec["workspaceName"]),
                browser_gateway=gateway,
                maximum=display_spec["maxDisplays"],
                gui_audit_factory=gui_audit_factory,
            )
        browser_rpc = None
        if syn_rpc is not None:
            from potbot.tools.syn_browser_route import installed_browser_route

            browser_rpc = installed_browser_route(
                syn_rpc,
                server.workspace_id,
                protected_mounts=tuple(paths.values())
                + tuple(path for path in (ai_config, ai_past) if path is not None),
            )
        browser_standing = None
        if leases is not None:
            from potbot.tools.browser_approvals import BrowserStandingStore

            parent = path.resolve(strict=True).parent
            private = parent / "browser-standing"
            parent_info = parent.stat()
            if (
                parent_info.st_uid == os.getuid()
                and not parent_info.st_mode & 0o077
                and not any(
                    private.is_relative_to(mount) or mount.is_relative_to(private)
                    for mount in (
                        *paths.values(),
                        *(p for p in (ai_config, ai_past) if p is not None),
                    )
                )
            ):
                private.mkdir(mode=0o700, exist_ok=True)
                if private.resolve(strict=True) == private:
                    browser_standing = BrowserStandingStore(
                        private / "approvals.json", server.workspace_id, principal
                    )
        remote_owner = None
        if owner_spec is not None:
            from potbot.domain.auth import WorkspaceContext
            from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorClient

            key = os.environ.get("POTBOT_XPRA_APPROVAL_KEY")
            if not key:
                raise ScopeDeniedError("Native owner broker host key missing")
            try:
                remote_owner = NativeOwnerOperatorClient.connect(
                    Path(owner_spec["socket"]),
                    WorkspaceContext(server.workspace_id, principal),
                    approval_key=key,
                )
            except DomainError:
                # A failed optional broker cannot authorize a native session.
                # Ordinary Xpra remains usable; preparation fails closed.
                print(
                    "[Potbot] Native owner broker unavailable; native sign-in disabled.", flush=True
                )
        try:
            return XpraApplicationSupervisor(
                workspace_id=server.workspace_id,
                principal_id=principal,
                recipes=recipes,
                backend=xbackend,
                ledger=ledger,
                browser_leases=leases,
                browser_standing=browser_standing,
                browser_rpc=browser_rpc,
                agent_displays=pool,
                gui_audit_factory=gui_audit_factory,
                ai_monitor=None,
                native_owner_operator=remote_owner,
            )
        except BaseException:
            if remote_owner is not None:
                remote_owner.shutdown()
            raise
    except BaseException:
        if gateway is not None:
            gateway.stop()
        raise
