"""Host-only concrete native owner runtime factory; no public registration.

The factory cannot create qualification evidence. It rechecks the trusted,
exact signed-image evidence and installed binaries each time, and constructs
a lazy one-shot reservation before dispatch. Any partial resource survives in
that reservation until explicit, verified retirement.
"""

from __future__ import annotations

import os
import platform
import socket
import stat
import threading
from collections.abc import Callable
from pathlib import Path
from subprocess import Popen
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_cgroup import NativeOwnerCgroup, _require_join_pin
from potbot.tools.native_owner_display import NativeOwnerDisplayLease, _require_xpra_pin
from potbot.tools.native_owner_process import ScopedNativeOwnerProcess
from potbot.tools.native_owner_runtime_plan import require_native_owner_qualification
from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger


def _protected_root(path: Path, *, private: bool) -> None:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise CapabilityUnavailableError("Native owner root redirected")
    for parent in (path, *path.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise CapabilityUnavailableError("Native owner root custody unavailable")
    if private and stat.S_IMODE(path.lstat().st_mode) != 0o700:
        raise CapabilityUnavailableError("Native owner root is not private")


class QualifiedNativeOwnerRuntimeFactory:
    """Binds one independently authenticated workspace owner to host resources."""

    def __init__(
        self,
        *,
        owner: WorkspaceContext,
        runtime: SharedWorkspaceRuntime,
        ledger: WorkspaceLeaseLedger,
        display_root: Path,
        cgroup_root: Path,
        qualification: Path,
        qualification_sha256: str,
        join_sha256: str,
        xpra_sha256: str,
    ) -> None:
        if not isinstance(owner, WorkspaceContext):
            raise ScopeDeniedError("Native owner factory needs a trusted owner")
        self.owner, self.runtime, self.ledger = owner, runtime, ledger
        self.display_root, self.cgroup_root = display_root, cgroup_root
        self.qualification = qualification
        self.qualification_sha256 = qualification_sha256
        self.join_sha256, self.xpra_sha256 = join_sha256, xpra_sha256
        self._lock = threading.Lock()
        self._reservations: dict[UUID, _Reservation] = {}

    def require_qualified(self, scope: NativeOwnerScope) -> None:
        if type(scope) is not NativeOwnerScope or scope.actor != self.owner:
            raise ScopeDeniedError("Native owner factory scope denied")
        if (
            platform.system() != "Linux"
            or os.geteuid() != 0
            or not self.display_root.is_relative_to(Path("/run"))
            or self.display_root == Path("/run")
            or self.cgroup_root.name != "potbot-native-owner"
            or not self.cgroup_root.is_relative_to(Path("/sys/fs/cgroup"))
        ):
            raise CapabilityUnavailableError(
                "Native owner factory requires the qualified Linux host"
            )
        try:
            _protected_root(self.display_root, private=True)
            _protected_root(self.cgroup_root, private=False)
            _protected_root(self.qualification.parent, private=True)
            guest_roots = tuple(
                p.resolve(strict=True)
                for p in (
                    self.runtime.rootfs,
                    self.runtime.home,
                    self.runtime.model_staging,
                    self.runtime.shared_models,
                    self.runtime.shared_tools,
                    self.runtime.ai_config_dir,
                    self.runtime.ai_history_dir,
                    self.runtime.shared_skills,
                )
                if p is not None
            )
            if any(
                root.is_relative_to(guest) or guest.is_relative_to(root)
                for root in (self.display_root, self.qualification.parent, self.cgroup_root)
                for guest in guest_roots
            ):
                raise ScopeDeniedError("Native owner configuration overlaps guest storage")
            require_native_owner_qualification(
                ledger=self.ledger,
                runtime=self.runtime,
                workspace_id=self.owner.workspace_id,
                qualification=self.qualification,
                qualification_sha256=self.qualification_sha256,
                join_sha256=self.join_sha256,
                xpra_sha256=self.xpra_sha256,
            )
            _require_join_pin(self.join_sha256)
            _require_xpra_pin(self.xpra_sha256)
        except OSError:
            raise CapabilityUnavailableError(
                "Native owner factory qualification unavailable"
            ) from None

    def reserve(
        self, scope: NativeOwnerScope, *, still_approved: Callable[[], bool]
    ) -> _Reservation:
        self.require_qualified(scope)
        if not callable(still_approved) or not still_approved():
            raise ScopeDeniedError("Native owner reservation not approved")
        with self._lock:
            if scope.session in self._reservations or len(self._reservations) >= 64:
                raise StateMismatchError("Native owner runtime reservation already used or full")
            result = _Reservation(self, scope, still_approved)
            # Retain the exact reservation (including failures); never reuse a
            # session ID or lose a partially allocated resource handle.
            self._reservations[scope.session] = result
            return result


class _Reservation:
    """Lazy resource allocation so lifecycle owns this handle before spawn."""

    def __init__(
        self,
        factory: QualifiedNativeOwnerRuntimeFactory,
        scope: NativeOwnerScope,
        approved: Callable[[], bool],
    ) -> None:
        self._factory, self._scope, self._approved = factory, scope, approved
        self._lock = threading.RLock()
        self._attempted = False
        self._fenced = False
        self._retirement: bool | None = None
        self._browser_group: NativeOwnerCgroup | None = None
        self._display_group: NativeOwnerCgroup | None = None
        self._display: NativeOwnerDisplayLease | None = None
        self._adapter: ScopedNativeOwnerProcess | None = None
        self._allocation_uncertain = False

    def healthy(self) -> bool:
        with self._lock:
            if self._fenced or not self._approved():
                return False
            if self._adapter is not None:
                return self._adapter.healthy()
            return not self._attempted

    def start(self, gateway_path: Path, still_approved: Callable[[], bool]) -> Popen[bytes]:
        with self._lock:

            def admitted() -> bool:
                return not self._fenced and self._approved() and still_approved()

            if self._attempted or not admitted():
                raise StateMismatchError("Native owner runtime already attempted or revoked")
            self._attempted = True
            factory = self._factory
            factory.require_qualified(self._scope)
            if not admitted():
                raise StateMismatchError("Native owner runtime revoked before allocation")
            # Constructors can fail after partial system-level allocation.
            # Preserve a failure fence rather than claiming clean settlement.
            self._allocation_uncertain = True
            self._display_group = NativeOwnerCgroup(factory.cgroup_root)
            self._allocation_uncertain = False
            if not admitted():
                raise StateMismatchError("Native owner runtime revoked after display reservation")
            self._allocation_uncertain = True
            self._browser_group = NativeOwnerCgroup(factory.cgroup_root)
            self._allocation_uncertain = False
            if not admitted():
                raise StateMismatchError("Native owner runtime revoked after browser reservation")
            self._display = NativeOwnerDisplayLease(
                scope=self._scope,
                operator_root=factory.display_root,
                xpra_sha256=factory.xpra_sha256,
                join_sha256=factory.join_sha256,
                resources=self._display_group,
                still_approved=admitted,
            )
            if not admitted():
                raise StateMismatchError("Native owner display revoked before startup")
            self._display.start()
            self._adapter = ScopedNativeOwnerProcess(
                scope=self._scope,
                display=self._display,
                cgroup=self._browser_group,
                ledger=factory.ledger,
                runtime=factory.runtime,
                qualification=factory.qualification,
                qualification_sha256=factory.qualification_sha256,
                join_sha256=factory.join_sha256,
                xpra_sha256=factory.xpra_sha256,
            )
            return self._adapter.start(gateway_path, admitted)

    def claim_viewer(self, scope: NativeOwnerScope) -> socket.socket:
        with self._lock:
            if scope != self._scope or not self.healthy() or self._adapter is None:
                raise ScopeDeniedError("Native owner runtime viewer not available")
            return self._adapter.claim_viewer(scope)

    def retire(self) -> bool:
        with self._lock:
            self._fenced = True
            if self._retirement is not None:
                return self._retirement
            if self._adapter is not None:
                try:
                    self._retirement = self._adapter.retire() is True
                except Exception:
                    self._retirement = False
                return self._retirement
            # No browser dispatch occurred before the adapter was constructed.
            # Attempt all known cleanup, but preserve uncertainty of any
            # constructor which may have allocated an unreturned handle.
            clean = not self._allocation_uncertain
            if self._display is not None:
                try:
                    self._display.fence_viewer()
                    clean = self._display.retire() is True and clean
                except Exception:
                    clean = False
            elif self._display_group is not None:
                try:
                    clean = self._display_group.retire(dispatch_fenced=True) is True and clean
                except Exception:
                    clean = False
            if self._browser_group is not None:
                try:
                    clean = self._browser_group.retire(dispatch_fenced=True) is True and clean
                except Exception:
                    clean = False
            self._retirement = clean
            return clean
