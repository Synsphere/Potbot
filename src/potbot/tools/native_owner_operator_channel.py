"""Host-only persistent native owner operator channel.

The privileged side accepts one authenticated local controller, never an
agent or arbitrary executable. The root factory is injected only by a trusted
host bootstrap; the remote side cannot alter its image pin or qualification.
The same controller connection owns all approvals and viewer FDs. EOF fences
and retires its whole native-owner scope. No production socket is opened here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import select
import socket
import stat
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError, ScopeDeniedError, StateMismatchError
from potbot.tools.browser_approval_proof import (
    native_owner_preparation,
    verify_native_owner_approval,
    verify_native_owner_preparation,
    verify_native_owner_viewer,
)
from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
from potbot.tools.native_owner_lifecycle import NativeOwnerLifecycle, NativeOwnerRuntimeFactory
from potbot.tools.native_owner_viewer import NativeOwnerViewer, NativeOwnerViewerAuthority

_LIMIT = 16384
_HEX32 = re.compile(r"[a-f0-9]{32}\Z")
_HEX64 = re.compile(r"[a-f0-9]{64}\Z")


def _peer_uid(channel: socket.socket) -> int:
    return struct.unpack(
        "3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    )[1]


def _proof(key: str, owner: WorkspaceContext, challenge: str) -> str:
    if not isinstance(key, str) or len(key) < 32 or not _HEX64.fullmatch(challenge):
        raise ScopeDeniedError("Native owner controller challenge invalid")
    return hmac.new(
        key.encode(),
        f"potbot-native-owner-controller/v1\n{owner.workspace_id}\n{owner.principal_id}\n{challenge}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _send(channel: socket.socket, value: dict, fd: int | None = None) -> None:
    data = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    if not 0 < len(data) <= _LIMIT:
        raise ScopeDeniedError("Native owner control frame too large")
    if socket.send_fds(channel, [data], [] if fd is None else [fd]) != len(data):
        raise StateMismatchError("Native owner control send uncertain")


def _receive(channel: socket.socket, *, accept_fd: bool = False) -> tuple[dict, int | None]:
    data, fds, flags, _ = socket.recv_fds(channel, _LIMIT, 1, socket.MSG_CMSG_CLOEXEC)
    try:
        if not data or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or len(fds) > int(accept_fd):
            raise StateMismatchError("Native owner control closed or invalid frame")
        value = json.loads(data, object_pairs_hook=_unique)
        if type(value) is not dict:
            raise ValueError()
        fd = fds.pop() if fds else None
        return value, fd
    finally:
        for fd in fds:
            os.close(fd)


def _fields(value: dict, names: set[str]) -> None:
    if set(value) != names:
        raise ScopeDeniedError("Native owner operator request malformed")


class NativeOwnerOperatorSession:
    """Privileged owner-session adapter. Factory and approval key are host supplied."""

    def __init__(
        self,
        owner: WorkspaceContext,
        factory: NativeOwnerRuntimeFactory,
        *,
        controller_uid: int,
        approval_key: str,
    ):
        if type(controller_uid) is not int or controller_uid < 0:
            raise ScopeDeniedError("Invalid controller UID")
        self.owner, self.factory, self.uid, self.key = owner, factory, controller_uid, approval_key
        self.inbox = NativeOwnerApprovalInbox(owner)
        self.active = threading.Event()
        self.authority = NativeOwnerViewerAuthority(self.inbox, healthy=self.active.is_set)
        self.bindings: dict[str, NativeOwnerViewer] = {}
        self.used = False
        self.lock = threading.Lock()

    def serve(self, channel: socket.socket) -> None:
        with self.lock:
            if self.used:
                raise ScopeDeniedError("Native owner controller connection already used")
            self.used = True
        try:
            if channel.type & 0xF != socket.SOCK_SEQPACKET or _peer_uid(channel) != self.uid:
                raise ScopeDeniedError("Native owner controller peer denied")
            channel.settimeout(5)
            challenge = secrets.token_hex(32)
            _send(
                channel,
                {
                    "challenge": challenge,
                    "workspaceId": str(self.owner.workspace_id),
                    "principalId": str(self.owner.principal_id),
                },
            )
            hello, _ = _receive(channel)
            _fields(hello, {"proof"})
            if not isinstance(hello["proof"], str) or not hmac.compare_digest(
                hello["proof"], _proof(self.key, self.owner, challenge)
            ):
                raise ScopeDeniedError("Native owner controller authentication denied")
            self.active.set()
            _send(channel, {"ok": True})
            channel.settimeout(None)

            # A controller can disappear during the one-shot browser startup.
            # Poll only hangup/error, never consume command bytes here. Fence
            # immediately rather than waiting for the next idle receive.
            def witness_disconnect() -> None:
                poller = select.poll()
                poller.register(
                    channel, select.POLLHUP | select.POLLERR | getattr(select, "POLLRDHUP", 0)
                )
                try:
                    while self.active.is_set():
                        if poller.poll(200):
                            self.active.clear()
                            self.authority.shutdown()
                            return
                except (OSError, ValueError):
                    self.active.clear()
                    self.authority.shutdown()

            threading.Thread(
                target=witness_disconnect, name="potbot-native-owner-controller-fence", daemon=True
            ).start()
            while self.active.is_set():
                request, _ = _receive(channel)
                try:
                    data, fd = self.dispatch(request)
                except (DomainError, ValueError, TypeError, OSError, RuntimeError):
                    _send(channel, {"ok": False})
                    continue
                # A failed response is an uncertain delivery, not a rejection.
                # Close the entire channel rather than send a second response.
                _send(channel, {"ok": True, "data": data}, fd)
        except (DomainError, OSError, ValueError, TypeError):
            pass
        finally:
            self.active.clear()
            self.authority.shutdown()
            for binding in self.bindings.values():
                try:
                    binding.connection.close()
                except OSError:
                    pass
            self.bindings.clear()
            channel.close()

    def dispatch(self, request: dict) -> tuple[Any, int | None]:
        if not self.active.is_set():
            raise ScopeDeniedError("Native owner controller not active")
        op = request.get("op")
        if op == "list":
            _fields(request, {"op"})
            return self.inbox.list(self.owner), None
        if op == "prepare":
            _fields(request, {"op", "command", "issued", "proof"})
            verify_native_owner_preparation(
                self.key, self.owner, request["command"], request["issued"], request["proof"]
            )
            scope, url = native_owner_preparation(self.owner, request["command"])
            life = NativeOwnerLifecycle(self.inbox, scope, url, self.factory)
            return self.authority.register(life), None
        if op == "decide":
            _fields(request, {"op", "id", "revision", "scopeSha256", "decision", "issued", "proof"})
            verify_native_owner_approval(
                self.key,
                self.owner,
                request["id"],
                request["revision"],
                request["scopeSha256"],
                request["decision"],
                request["issued"],
                request["proof"],
            )
            return self.inbox.decide(
                self.owner,
                request["id"],
                request["revision"],
                request["scopeSha256"],
                request["decision"],
            ), None
        if op == "issue":
            _fields(request, {"op", "id", "revision", "scopeSha256", "nonce", "issued", "proof"})
            verify_native_owner_viewer(
                self.key,
                self.owner,
                request["id"],
                request["revision"],
                request["scopeSha256"],
                request["nonce"],
                request["issued"],
                request["proof"],
            )
            return self.authority.issue(
                self.owner,
                request["id"],
                request["revision"],
                request["scopeSha256"],
                request["nonce"],
            ), None
        if op == "consume":
            _fields(request, {"op", "ticket"})
            if len(self.bindings) >= 64:
                raise ScopeDeniedError("Native viewer binding limit")
            binding = self.authority.consume(request["ticket"])
            handle = secrets.token_hex(16)
            self.bindings[handle] = binding
            return {"handle": handle}, binding.connection.fileno()
        if op in {"live", "release"}:
            _fields(request, {"op", "handle"})
            handle = request["handle"]
            if type(handle) is not str or not _HEX32.fullmatch(handle):
                raise ScopeDeniedError("Invalid native viewer binding")
            if op == "release":
                binding = self.bindings.pop(handle, None)
                if binding is None:
                    raise ScopeDeniedError("Unknown native viewer binding")
                self.authority.release(binding)
                return True, None
            binding = self.bindings.get(handle)
            return binding is not None and self.authority.still_live(binding), None
        raise ScopeDeniedError("Unknown native owner operator action")


@dataclass(frozen=True, slots=True)
class RemoteNativeOwnerViewer:
    handle: str
    connection: socket.socket


class NativeOwnerOperatorClient:
    """One bounded authenticated channel; never retry uncertain dispatch."""

    def __init__(
        self,
        channel: socket.socket,
        owner: WorkspaceContext,
        *,
        approval_key: str,
        expected_server_uid: int = 0,
    ):
        self.channel, self.owner = channel, owner
        self.lock = threading.RLock()
        self.state_lock = threading.Lock()
        self.closed = False
        self.bindings: dict[str, socket.socket] = {}
        try:
            if (
                channel.type & 0xF != socket.SOCK_SEQPACKET
                or _peer_uid(channel) != expected_server_uid
            ):
                raise ScopeDeniedError("Native owner broker peer denied")
            channel.settimeout(5)
            challenge, _ = _receive(channel)
            _fields(challenge, {"challenge", "workspaceId", "principalId"})
            if challenge["workspaceId"] != str(owner.workspace_id) or challenge[
                "principalId"
            ] != str(owner.principal_id):
                raise ScopeDeniedError("Native owner controller scope mismatch")
            _send(channel, {"proof": _proof(approval_key, owner, challenge["challenge"])})
            reply, _ = _receive(channel)
            if reply != {"ok": True}:
                raise ScopeDeniedError("Native owner broker authentication denied")
            channel.settimeout(180)  # approval may launch the native browser once.
        except BaseException:
            self.shutdown()
            raise

    @classmethod
    def connect(cls, path: Path, owner: WorkspaceContext, *, approval_key: str):
        """Only a root-owned endpoint in a protected /run directory."""
        if os.name != "posix" or not path.is_absolute() or not path.is_relative_to(Path("/run")):
            raise ScopeDeniedError("Native owner broker socket outside host runtime")
        try:
            if path.resolve(strict=True) != path:
                raise ScopeDeniedError("Native owner broker endpoint redirected")
            for parent in path.parents:
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    raise ScopeDeniedError("Native owner broker directory custody denied")
            info = path.lstat()
            if (
                not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o660
            ):
                raise ScopeDeniedError("Native owner broker socket custody denied")
            channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            try:
                channel.settimeout(5)
                channel.connect(str(path))
                return cls(channel, owner, approval_key=approval_key)
            except BaseException:
                channel.close()
                raise
        except OSError:
            raise ScopeDeniedError("Native owner broker unavailable") from None

    def healthy(self) -> bool:
        with self.state_lock:
            if self.closed:
                return False
            try:
                watch = select.poll()
                watch.register(
                    self.channel, select.POLLHUP | select.POLLERR | getattr(select, "POLLRDHUP", 0)
                )
                return not watch.poll(0)
            except (OSError, ValueError):
                return False

    def call(self, request: dict, *, fd: bool = False):
        with self.lock:
            if self.closed:
                raise ScopeDeniedError("Native owner controller channel closed")
            received = None
            try:
                _send(self.channel, request)
                reply, received = _receive(self.channel, accept_fd=fd)
                denied = reply == {"ok": False} and received is None
                if not denied:
                    _fields(reply, {"ok", "data"})
                    if reply["ok"] is not True or (received is not None) != fd:
                        raise StateMismatchError("Native owner broker reply invalid")
            except (OSError, DomainError, ValueError, TypeError):
                if received is not None:
                    os.close(received)
                self.shutdown()
                raise StateMismatchError(
                    "Native owner controller action uncertain; do not retry"
                ) from None
            if denied:
                raise ScopeDeniedError("Native owner controller action denied")
            return reply["data"], received

    def list(self) -> list[dict]:
        return self.call({"op": "list"})[0]

    def prepare(self, scope: NativeOwnerScope, url: str, *, issued: int, proof: str) -> dict:
        if scope.actor != self.owner:
            raise ScopeDeniedError("Native owner scope mismatch")
        command = {
            "confirm": True,
            "workspaceId": str(self.owner.workspace_id),
            "principalId": str(self.owner.principal_id),
            "sessionId": scope.session.hex,
            "accountId": str(scope.account),
            "taskSha256": scope.task_sha256,
            "primaryHost": scope.primary_host,
            "hosts": list(scope.hosts),
            "url": url,
        }
        return self.call({"op": "prepare", "command": command, "issued": issued, "proof": proof})[0]

    def decide(
        self, identifier: str, revision: int, digest: str, decision: str, *, issued: int, proof: str
    ) -> dict:
        return self.call(
            {
                "op": "decide",
                "id": identifier,
                "revision": revision,
                "scopeSha256": digest,
                "decision": decision,
                "issued": issued,
                "proof": proof,
            }
        )[0]

    def issue(
        self,
        actor: WorkspaceContext,
        identifier: str,
        revision: int,
        digest: str,
        nonce: str,
        *,
        issued: int,
        proof: str,
    ) -> dict:
        if actor != self.owner:
            raise ScopeDeniedError("Native owner viewer scope mismatch")
        return self.call(
            {
                "op": "issue",
                "id": identifier,
                "revision": revision,
                "scopeSha256": digest,
                "nonce": nonce,
                "issued": issued,
                "proof": proof,
            }
        )[0]

    def consume(self, token: str) -> RemoteNativeOwnerViewer:
        data, fd = self.call({"op": "consume", "ticket": token}, fd=True)
        try:
            _fields(data, {"handle"})
            if not isinstance(data["handle"], str) or not _HEX32.fullmatch(data["handle"]):
                raise ValueError()
            connection = socket.socket(fileno=fd)
            fd = None  # ownership transferred to the socket object
            with self.state_lock:
                if self.closed:
                    connection.close()
                    raise StateMismatchError(
                        "Native owner controller closed during descriptor receipt"
                    )
                self.bindings[data["handle"]] = connection
            return RemoteNativeOwnerViewer(data["handle"], connection)
        except BaseException:
            if fd is not None:
                os.close(fd)
            self.shutdown()
            raise

    def still_live(self, viewer: RemoteNativeOwnerViewer) -> bool:
        with self.state_lock:
            if self.bindings.get(viewer.handle) is not viewer.connection:
                return False
        try:
            return self.call({"op": "live", "handle": viewer.handle})[0] is True
        except DomainError:
            return False

    def release(self, viewer: RemoteNativeOwnerViewer) -> None:
        with self.state_lock:
            if self.bindings.get(viewer.handle) is not viewer.connection:
                raise ScopeDeniedError("Unknown local viewer")
            self.bindings.pop(viewer.handle)
        viewer.connection.close()
        self.call({"op": "release", "handle": viewer.handle})

    def shutdown(self) -> None:
        # Independent state lock; wake a blocked RPC immediately on owner loss.
        with self.state_lock:
            if self.closed:
                return
            self.closed = True
            for connection in self.bindings.values():
                connection.close()
            self.bindings.clear()
            try:
                self.channel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.channel.close()
