"""Trusted-host bridge for one-shot native owner browser launch.

The caller must already have authenticated the distinct host-level owner
approval and qualified the exclusive sandbox launch. This module does not
expose a public API, add an agent app recipe or turn a path-scoped grant into
host-level authority. It only issues a private one-time pipe envelope.
"""

from __future__ import annotations

import json
import os
import secrets
import select
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_connect_gateway import BrowserConnectGateway
from potbot.tools.connect_policy import ConnectPolicy
from potbot.tools.native_owner_browser import (
    NativeOwnerGrant,
    native_browser_argv,
    network_namespace_identity,
)
from potbot.tools.temporary import allocate_private_posix_directory

_READY = b'{"phase":"native_browser_process_started"}\n'
_MAX_RECEIPT = 512


class NativeOwnerConnectGateway(BrowserConnectGateway):
    """A new owner-approved opaque host scope, not the old sign-in gateway."""

    def __init__(self, grant: NativeOwnerGrant) -> None:
        if not isinstance(grant, NativeOwnerGrant) or time.time() >= grant.expires_unix:
            raise ScopeDeniedError("Native owner grant is unavailable")
        self.grant = grant
        self._launch_lock = threading.Lock()
        self._issued = False
        self._closed = False
        self.directory = allocate_private_posix_directory(
            Path("/tmp"), prefix="potbot-native-owner-"
        )
        try:
            super().__init__(
                self.directory / "connect.sock",
                policy=ConnectPolicy(grant.hosts),
                token=secrets.token_urlsafe(32),
                deadline=time.monotonic() + max(0.0, grant.expires_unix - time.time()),
            )
        except Exception:
            self.directory.rmdir()
            raise

    def issue_launch(self, url: str) -> bytes:
        """One-use private pipe payload, never returned in approval JSON."""
        with self._launch_lock:
            grant = self.grant
            if (
                self._closed
                or self._issued
                or self.expired
                or self._server is None
                or self.policy.hosts != grant.hosts
                or time.time() >= grant.expires_unix
            ):
                raise ScopeDeniedError("Native owner launch not available")
            native_browser_argv(
                grant,
                port=1024,
                profile=Path("/home/.tmp/.potbot-owner-browser") / grant.session_id.hex,
                url=url,
            )
            # Measure the host namespace here, before the worker receives
            # the envelope. No externally supplied namespace identity.
            device, inode = network_namespace_identity()
            envelope: dict[str, Any] = {
                "mode": grant.mode,
                "ownerOnly": True,
                "sessionId": grant.session_id.hex,
                "primaryHost": grant.primary_host,
                "hosts": list(grant.hosts),
                "expiresUnix": grant.expires_unix,
                "parentNetDevice": device,
                "parentNetInode": inode,
                "gatewayToken": self.token,
                "url": url,
            }
            encoded = (
                json.dumps(envelope, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"
            )
            if len(encoded) > 4096:
                raise ScopeDeniedError("Native owner launch exceeds envelope limit")
            self._issued = True
            return encoded

    def close(self) -> None:
        with self._launch_lock:
            self._closed = True
            self.deadline = time.monotonic()
        self.stop()
        try:
            self.directory.rmdir()  # exact empty owned directory only
        except OSError:
            pass


class NativeOwnerLaunchChannel:
    """A trusted supervisor's one-shot startup handshake, not browser control.

    The process must be from the exact qualified sandbox recipe. Its cgroup
    and exclusive owner display remain the caller's responsibility. This
    class never attempts to control, inspect or replay browser actions.
    """

    def __init__(self, process: subprocess.Popen[bytes], gateway: NativeOwnerConnectGateway):
        if (
            not isinstance(gateway, NativeOwnerConnectGateway)
            or process.stdin is None
            or process.stdout is None
        ):
            raise ScopeDeniedError("Native owner private pipes unavailable")
        self._process = process
        self._gateway = gateway
        self._lock = threading.Lock()
        self._attempted = False

    def start(self, url: str, *, timeout: float = 120) -> dict[str, str]:
        if type(timeout) not in (int, float) or not 1 <= timeout <= 180:
            raise ScopeDeniedError("Native owner handshake timeout invalid")
        with self._lock:
            if self._attempted:
                raise StateMismatchError("Native owner startup already attempted")
            self._attempted = True
            try:
                process = self._process
                if process.poll() is not None or process.stdin is None or process.stdout is None:
                    raise StateMismatchError("Native owner launcher exited")
                payload = self._gateway.issue_launch(url)
                try:
                    if process.stdin.write(payload) != len(payload):
                        raise StateMismatchError("Native owner launch pipe write incomplete")
                    process.stdin.flush()
                finally:
                    process.stdin.close()  # no ongoing command channel
                deadline = min(time.monotonic() + timeout, self._gateway.deadline or 0.0)
                data = bytearray()
                while len(data) < _MAX_RECEIPT:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self._gateway.expired:
                        raise StateMismatchError("Native owner startup expired")
                    ready, _, _ = select.select(
                        [process.stdout.fileno()], [], [], min(0.25, remaining)
                    )
                    if not ready:
                        if process.poll() is not None:
                            raise StateMismatchError("Native owner launcher exited")
                        continue
                    chunk = os.read(process.stdout.fileno(), min(128, _MAX_RECEIPT - len(data)))
                    if not chunk:
                        raise StateMismatchError("Native owner startup pipe closed")
                    data.extend(chunk)
                    if b"\n" not in data:
                        continue
                    # Exact fixed-schema receipt only; no raw worker bytes,
                    # browser URLs/title or private page data escape this pipe.
                    if bytes(data) != _READY or process.poll() is not None:
                        raise StateMismatchError("Native owner process startup not confirmed")
                    return {"phase": "native_browser_process_started"}
                raise StateMismatchError("Native owner startup receipt exceeded limit")
            except Exception:
                # Uncertain startup is terminal for this one-time scope. The
                # caller must independently reconcile the scoped process/cgroup.
                try:
                    self._gateway.close()
                except Exception:
                    pass
                try:
                    if self._process.poll() is None:
                        self._process.terminate()
                except OSError:
                    pass
                raise StateMismatchError("Native owner startup failed or uncertain") from None
