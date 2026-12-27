"""Host-only one-shot standalone owner browser lifecycle.

No generic app recipe or HTTP preparation route is provided. A trusted
runtime adapter must independently qualify the signed image, native renderer
sandbox, isolated owner display and scoped process group before registration.
The lifecycle coordinates actual opaque gateway and startup handshake, and
revokes egress before attempting process/display retirement.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from subprocess import Popen
from typing import Any, Protocol

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError, ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
from potbot.tools.native_owner_browser import NativeOwnerGrant, native_browser_argv


class ScopedNativeOwnerRuntime(Protocol):
    """Trusted exclusive display and scoped process group, never an agent home.

    start must fence dispatch against cancellation and use only the signed
    native owner recipe. retire must confirm the scoped group is empty before
    retiring its exclusive display; false preserves the reconciliation fence.
    """

    def start(self, gateway_path: Path, still_approved: Callable[[], bool]) -> Popen[bytes]: ...
    def healthy(self) -> bool: ...
    def claim_viewer(self, scope: NativeOwnerScope) -> socket.socket: ...
    def retire(self) -> bool: ...


class NativeOwnerRuntimeFactory(Protocol):
    def require_qualified(self, scope: NativeOwnerScope) -> None: ...
    def reserve(
        self, scope: NativeOwnerScope, *, still_approved: Callable[[], bool]
    ) -> ScopedNativeOwnerRuntime: ...


class _Gateway(Protocol):
    @property
    def path(self) -> Path: ...
    @property
    def expired(self) -> bool: ...
    def start(self) -> None: ...
    def close(self) -> None: ...


class _Channel(Protocol):
    def start(self, url: str, *, timeout: float = 120) -> dict[str, str]: ...


def _gateway(grant: NativeOwnerGrant) -> _Gateway:
    from potbot.tools.native_owner_browser_host import NativeOwnerConnectGateway

    return NativeOwnerConnectGateway(grant)


def _channel(process: Popen[bytes], gateway: _Gateway) -> _Channel:
    from potbot.tools.native_owner_browser_host import (
        NativeOwnerConnectGateway,
        NativeOwnerLaunchChannel,
    )

    if not isinstance(gateway, NativeOwnerConnectGateway):
        raise ScopeDeniedError("Native gateway identity mismatch")
    return NativeOwnerLaunchChannel(process, gateway)


class NativeOwnerLifecycle:
    """Bind trusted launch/retirement callbacks to one immutable owner scope.

    The runtime adapter is a host implementation, not caller input. Nothing
    here admits a concrete runtime simply because a model or API says it is
    qualified. Launch remains unavailable until the real factory independently
    passes renderer, cgroup and exclusive-display acceptance.
    """

    def __init__(
        self,
        inbox: NativeOwnerApprovalInbox,
        scope: NativeOwnerScope,
        url: str,
        runtime_factory: NativeOwnerRuntimeFactory,
        *,
        gateway_factory: Callable[[NativeOwnerGrant], _Gateway] = _gateway,
        channel_factory: Callable[[Popen[bytes], _Gateway], _Channel] = _channel,
    ) -> None:
        self._inbox, self._scope, self._url = inbox, scope, url
        self._factory, self._gateway_factory, self._channel_factory = (
            runtime_factory,
            gateway_factory,
            channel_factory,
        )
        self._state = threading.RLock()
        self._dispatch = threading.Lock()
        self._stop = threading.Event()
        self._registered = False
        self._viewer_ready = False
        self._attempted = False
        self._gateway: _Gateway | None = None
        self._runtime: ScopedNativeOwnerRuntime | None = None
        self._process: Popen[bytes] | None = None
        self._cleanup: bool | None = None
        self._retirement_attempted = False
        self._watch: threading.Thread | None = None

    def request(self) -> dict[str, Any]:
        with self._state:
            if self._registered or self._stop.is_set():
                raise StateMismatchError("Native owner lifecycle already registered or closed")
            self._factory.require_qualified(self._scope)
            result = self._inbox.request(self._scope, activate=self.activate, cancel=self.cancel)
            self._registered = True
            return result

    def activate(self, grant: NativeOwnerGrant, still_approved: Callable[[], bool]) -> None:
        def admitted() -> bool:
            return not self._stop.is_set() and still_approved() and time.time() < grant.expires_unix

        try:
            with self._dispatch:
                with self._state:
                    if (
                        self._attempted
                        or not self._registered
                        or not admitted()
                        or grant.session_id != self._scope.session
                        or grant.primary_host != self._scope.primary_host
                        or grant.hosts != self._scope.hosts
                    ):
                        raise ScopeDeniedError("Native owner launch outside current scope")
                    self._attempted = True
                    self._factory.require_qualified(self._scope)
                    native_browser_argv(
                        grant,
                        port=1024,
                        profile=Path("/home/.tmp/.potbot-owner-browser") / grant.session_id.hex,
                        url=self._url,
                    )
                    if not admitted():
                        raise StateMismatchError("Native owner launch revoked before gateway")
                    gateway = self._gateway_factory(grant)
                    self._gateway = gateway
                    gateway.start()
                if not admitted():
                    raise StateMismatchError("Native owner launch revoked")
                runtime = self._factory.reserve(self._scope, still_approved=admitted)
                self._runtime = runtime
                if not admitted() or not runtime.healthy():
                    raise StateMismatchError("Native owner runtime unavailable")
                process = runtime.start(gateway.path, admitted)
                self._process = process
                if not admitted() or not runtime.healthy():
                    raise StateMismatchError("Native owner startup lost scope")
                remaining = min(120.0, grant.expires_unix - time.time())
                if remaining < 1:
                    raise StateMismatchError("Native owner startup expired")
                receipt = self._channel_factory(process, gateway).start(
                    self._url, timeout=remaining
                )
                if (
                    receipt != {"phase": "native_browser_process_started"}
                    or not admitted()
                    or gateway.expired
                    or process.poll() is not None
                    or not runtime.healthy()
                ):
                    raise StateMismatchError("Native owner startup not confirmed")
                with self._state:
                    self._viewer_ready = True
                self._watch = threading.Thread(
                    target=self._monitor,
                    args=(admitted, gateway, runtime, process),
                    daemon=True,
                    name="native-owner-liveness",
                )
                self._watch.start()
        except Exception:
            try:
                self.cancel()
            except Exception:
                pass
            raise StateMismatchError(
                "Native owner launch unavailable or uncertain; do not replay"
            ) from None

    def viewer_active(
        self, actor: WorkspaceContext, identifier: str, revision: int, scope_sha256: str
    ) -> bool:
        """Renew no authority; check the exact original viewer scope."""
        try:
            self._inbox.require_active_viewer(
                actor, self._scope, identifier, revision, scope_sha256
            )
            with self._state:
                return bool(
                    not self._stop.is_set()
                    and self._viewer_ready
                    and self._runtime is not None
                    and self._gateway is not None
                    and not self._gateway.expired
                    and self._runtime.healthy()
                )
        except (DomainError, OSError):
            return False

    def claim_viewer(
        self, actor: WorkspaceContext, identifier: str, revision: int, scope_sha256: str
    ) -> socket.socket:
        """Trusted authenticated owner adapter only; never an agent stream."""
        self._inbox.require_active_viewer(actor, self._scope, identifier, revision, scope_sha256)
        with self._state:
            runtime, gateway = self._runtime, self._gateway
            if (
                self._stop.is_set()
                or not self._viewer_ready
                or runtime is None
                or gateway is None
                or gateway.expired
                or not runtime.healthy()
            ):
                raise ScopeDeniedError("Native owner viewer is not active")
            connection = runtime.claim_viewer(self._scope)
            try:
                self._inbox.require_active_viewer(
                    actor, self._scope, identifier, revision, scope_sha256
                )
                if self._stop.is_set() or gateway.expired or not runtime.healthy():
                    raise ScopeDeniedError("Native owner viewer revoked")
                return connection
            except BaseException:
                connection.close()
                raise

    def _monitor(
        self,
        admitted: Callable[[], bool],
        gateway: _Gateway,
        runtime: ScopedNativeOwnerRuntime,
        process: Popen[bytes],
    ) -> None:
        try:
            while not self._stop.wait(0.25):
                if (
                    not admitted()
                    or gateway.expired
                    or process.poll() is not None
                    or not runtime.healthy()
                ):
                    break
        except Exception:
            pass
        try:
            self.cancel()
        except StateMismatchError:
            pass  # recorded as indeterminate; never retry automatically

    def cancel(self) -> None:
        self._stop.set()
        # Revoke egress before waiting on a potentially slow runtime launch.
        # This also interrupts the one-shot handshake's deadline check.
        with self._state:
            self._viewer_ready = False
            gateway, self._gateway = self._gateway, None
            if gateway is not None:
                try:
                    gateway.close()
                except Exception:
                    self._cleanup = False
        with self._dispatch:
            with self._state:
                if self._cleanup is None:
                    confirmed = True
                    if self._runtime is not None:
                        self._retirement_attempted = True
                        try:
                            confirmed = self._runtime.retire() is True
                        except Exception:
                            confirmed = False
                    self._cleanup = confirmed
                elif (
                    self._runtime is not None
                    and self._cleanup is False
                    and not self._retirement_attempted
                ):
                    # Even when gateway cleanup was uncertain, attempt exact
                    # process/display retirement; do not claim clean settlement.
                    self._retirement_attempted = True
                    try:
                        self._runtime.retire()
                    except Exception:
                        pass
                if self._cleanup is True:
                    self._runtime = None
                    self._process = None
                # An indeterminate leaf/display remains attached to the
                # exact scope for later host reconciliation, never replay.
                clean = self._cleanup is True
            self._inbox.settle_lifecycle(self._scope, clean=clean)
        if not clean:
            raise StateMismatchError("Native owner runtime retirement uncertain")
