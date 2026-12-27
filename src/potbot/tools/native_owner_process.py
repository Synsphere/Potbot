"""Root-side native owner process adapter; no public registration or launch API."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_cgroup import NativeOwnerCgroup
from potbot.tools.native_owner_runtime_plan import prepare_native_owner_launch
from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

_JOIN = Path("/usr/local/libexec/potbot-cgroup-join")


class ExclusiveOwnerDisplay(Protocol):
    """A separately qualified, one-owner display lease, not a general Xpra stream."""

    scope: NativeOwnerScope
    display: int
    root: Path
    authority: Path

    def healthy(self) -> bool: ...
    def retire(self) -> bool: ...


def _require_join_pin(expected: str) -> None:
    if (
        not isinstance(expected, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected)
        or _JOIN.resolve(strict=True) != _JOIN
    ):
        raise CapabilityUnavailableError("Native owner join helper unqualified")
    for parent in _JOIN.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise CapabilityUnavailableError("Native owner join helper custody unavailable")
    fd = os.open(_JOIN, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o6022
            or not info.st_mode & stat.S_IXUSR
            or hashlib.file_digest(file, "sha256").hexdigest() != expected
        ):
            raise CapabilityUnavailableError("Native owner join helper differs from pin")


class ScopedNativeOwnerProcess:
    """Implements the trusted lifecycle's process/display contract.

    The qualified display is reserved by a separate host-only factory. This
    adapter has no way to acquire a viewer, permit account access or bypass
    approval. Nothing registers it in the live service until Linux acceptance.
    """

    def __init__(
        self,
        *,
        scope: NativeOwnerScope,
        display: ExclusiveOwnerDisplay,
        cgroup: NativeOwnerCgroup,
        ledger: WorkspaceLeaseLedger,
        runtime: SharedWorkspaceRuntime,
        qualification: Path,
        qualification_sha256: str,
        join_sha256: str,
    ) -> None:
        if display.scope != scope:
            raise CapabilityUnavailableError("Native owner display scope differs")
        self._scope, self._display, self._group = scope, display, cgroup
        self._display_identity = (display.display, display.root, display.authority)
        self._ledger, self._runtime = ledger, runtime
        self._qualification, self._qualification_sha256 = qualification, qualification_sha256
        self._join_sha256 = join_sha256
        self._lock = threading.RLock()
        self._attempted = False
        self._dispatch_attempted = False
        self._fenced = False
        self._closed = False
        self._process: subprocess.Popen[bytes] | None = None

    def _display_current(self) -> bool:
        return (
            self._display.scope == self._scope
            and (self._display.display, self._display.root, self._display.authority)
            == self._display_identity
            and self._display.healthy()
        )

    def start(
        self, gateway_path: Path, still_approved: Callable[[], bool]
    ) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._attempted or self._fenced or not still_approved():
                raise StateMismatchError("Native owner process not approved or already attempted")
            self._attempted = True
            if not self.healthy():
                raise CapabilityUnavailableError(
                    "Native owner display or resource group unavailable"
                )
            _require_join_pin(self._join_sha256)
            # bwrap's host setup JSON is not an authentication receipt; discard
            # it rather than recording it. The separate worker pipe emits only
            # the fixed one-time startup result.
            status = os.open(os.devnull, os.O_WRONLY | os.O_CLOEXEC)
            try:
                plan = prepare_native_owner_launch(
                    ledger=self._ledger,
                    runtime=self._runtime,
                    workspace_id=self._scope.actor.workspace_id,
                    session_id=self._scope.session,
                    qualification=self._qualification,
                    qualification_sha256=self._qualification_sha256,
                    join_sha256=self._join_sha256,
                    display=self._display.display,
                    display_root=self._display.root,
                    authority=self._display.authority,
                    gateway=gateway_path,
                    status_fd=status,
                )
                try:
                    if not still_approved() or not self._display_current():
                        raise StateMismatchError("Native owner dispatch revoked before joining")
                    leaf = self._group._claim_join_path()
                    _require_join_pin(self._join_sha256)
                    if not still_approved():
                        raise StateMismatchError("Native owner dispatch revoked")
                    self._dispatch_attempted = True
                    # Helper joins before exec; never launch outside the scope.
                    # No shell, strace, debug transport, credential environment,
                    # browser output or process-command inspection.
                    self._process = subprocess.Popen(
                        (str(_JOIN), str(leaf), "--", *plan.argv),
                        cwd="/",
                        env={"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"},
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        pass_fds=plan.pass_fds,
                    )
                finally:
                    for fd in plan.pass_fds:
                        if fd != status:
                            os.close(fd)
            finally:
                os.close(status)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if (
                    not still_approved()
                    or not self._display_current()
                    or self._process.poll() is not None
                ):
                    break
                if self._group.snapshot().populated:
                    return self._process
                time.sleep(0.025)
            # Lifecycle revokes gateway first, then reaps and retires this
            # exact scope; no automatic launch retry on any uncertain outcome.
            raise StateMismatchError("Native owner cgroup admission unconfirmed")

    def healthy(self) -> bool:
        with self._lock:
            try:
                if self._fenced or not self._display_current():
                    return False
                meta = self._group.snapshot()
                if self._process is None:
                    return not self._dispatch_attempted and not meta.populated
                return self._process.poll() is None and meta.populated
            except (OSError, CapabilityUnavailableError):
                return False

    def retire(self) -> bool:
        """Called only after the lifecycle revokes opaque egress."""
        with self._lock:
            self._fenced = True
            if self._closed:
                return True
            process = self._process
            # A spawn with no returned process handle is indeterminate. Never
            # remove the leaf/display if a delayed helper might still join it.
            if self._dispatch_attempted and process is None:
                return False
            try:
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=2)
                    if process.poll() is None:
                        return False
                    for stream in (process.stdin, process.stdout):
                        if stream is not None:
                            stream.close()
                if not self._group.retire(dispatch_fenced=True):
                    return False
                if not self._display.retire():
                    return False
            except (OSError, subprocess.TimeoutExpired, CapabilityUnavailableError):
                return False
            self._closed = True
            return True
