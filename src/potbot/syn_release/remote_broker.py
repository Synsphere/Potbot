"""One Root process owns each native Syn receiver; jobs use private local IPC."""

from __future__ import annotations

import os
import secrets
import socket
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from potbot.domain.errors import IndeterminateExecutionError, ScopeDeniedError, StateMismatchError
from potbot.syn_release.mesh_endpoint import _peer as peer_credentials
from potbot.syn_release.mesh_endpoint import root_path
from potbot.syn_release.native_client import native_client

PROFILE = "potbot.native-remote-broker/1"
METHODS = frozenset(
    {
        "authority.update",
        "effect.admit",
        "effect.status",
        "effect.renew",
        "effect.cancel",
        "effect.output",
        "apps.list",
        "apps.start",
        "apps.status",
        "apps.stop",
        "stream.open",
        "stream.exchange",
        "stream.input",
        "stream.close",
    }
)


@dataclass(frozen=True)
class BrokerAccess:
    """Root installs one exact primary UID/GID; supplemental groups confer no authority."""

    uid: int = 0
    gid: int = 0

    @property
    def socket_mode(self) -> int:
        return 0o660 if self.uid else 0o600

    @property
    def directory_mode(self) -> int:
        return 0o710 if self.uid else 0o700

    def allows(self, uid: int, gid: int) -> bool:
        return uid == 0 or (uid, gid) == (self.uid, self.gid)

    def check_socket(self, info: os.stat_result) -> None:
        if (
            info.st_uid != 0
            or not stat.S_ISSOCK(info.st_mode)
            or stat.S_IMODE(info.st_mode) != self.socket_mode
            or (self.uid and info.st_gid != self.gid)
        ):
            raise ScopeDeniedError("Native remote broker differs from its installed client access")

    def check_directory(self, info: os.stat_result) -> None:
        if (
            info.st_uid != 0
            or not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != self.directory_mode
            or (self.uid and info.st_gid != self.gid)
        ):
            raise ScopeDeniedError("Native remote broker parent differs from its installed client")


def broker_access(value: dict[str, Any]) -> BrokerAccess:
    if "broker_client" not in value:
        return BrokerAccess()
    selected = value["broker_client"]
    if (
        type(selected) is not dict
        or set(selected) != {"uid", "gid"}
        or any(type(item) is not int or not 0 < item < 2**31 for item in selected.values())
    ):
        raise ScopeDeniedError(
            "Native broker client requires one explicit non-Root primary UID/GID"
        )
    return BrokerAccess(**selected)


@dataclass(frozen=True)
class RemoteReply:
    result: dict[str, Any]


class NativeRouteProxy:
    def __init__(self, profile: Any) -> None:
        self.profile = profile
        self.path = Path(profile.value["broker_socket"])
        # Existing dispatch health calls are proxied to the sole receiver.
        self.carrier = self

    def _request(self, operation: str, params: dict[str, Any]) -> Any:
        bridge = getattr(self.profile, "bridge", None)
        if bridge is not None:
            return bridge.request(self.profile, operation, params)
        protocol = native_client("operator_protocol")
        peer_uid, receive, send = protocol.peer_uid, protocol.receive, protocol.send

        access = broker_access(self.profile.value)
        if not access.allows(os.geteuid(), os.getegid()):
            raise ScopeDeniedError("This process is not the installed native broker client")
        before = root_path(self.path)
        access.check_directory(root_path(self.path.parent))
        access.check_socket(before)
        nonce = secrets.token_hex(32)
        request = {
            "profile": PROFILE,
            "nonce": nonce,
            "profileSha256": self.profile.sha256,
            "workspaceId": str(self.profile.context.workspace_id),
            "principalId": str(self.profile.context.principal_id),
            "operation": operation,
            "params": params,
        }
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                channel.settimeout(20)
                channel.connect(str(self.path))
                after = self.path.lstat()
                if peer_uid(channel) != 0 or (before.st_dev, before.st_ino) != (
                    after.st_dev,
                    after.st_ino,
                ):
                    raise ScopeDeniedError("Native remote broker owner or endpoint changed")
                send(channel, request)
                response = receive(channel)
        except (OSError, ValueError):
            # No automatic reconnect/retry after an uncertain work submission.
            raise IndeterminateExecutionError(
                "Native remote broker reply was not confirmed"
            ) from None
        if (
            set(response) != {"profile", "nonce", "profileSha256", "ok", "result", "error"}
            or response["profile"] != PROFILE
            or response["nonce"] != nonce
            or response["profileSha256"] != self.profile.sha256
            or type(response["ok"]) is not bool
        ):
            raise StateMismatchError("Native remote broker reply differs from this exact request")
        if response["ok"] is not True:
            if response["error"] == "outcome_unknown":
                raise IndeterminateExecutionError(
                    "Remote outcome needs its original effect receipt"
                )
            raise ScopeDeniedError("The native remote route is unavailable in this scope")
        return response["result"]

    @property
    def last_proof(self) -> dict[str, Any] | None:
        result = self._request("status", {})
        return dict(result) if result is not None else None

    def exchange(self, operation: str) -> Any:
        if operation != "status":
            raise ScopeDeniedError("The native remote proxy does not expose the Syn receive queue")
        return self._request("health", {})

    def observe(self) -> Any:
        return self.exchange("status")

    def call(self, method: str, params: dict[str, Any]) -> RemoteReply:
        if method not in METHODS:
            raise ScopeDeniedError("Native remote job method is not installed")
        return RemoteReply(self._request("call", {"method": method, "params": params}))

    def grant(self) -> Any:
        from potbot.tools.remote_workspace_runner import parse_grant

        return parse_grant(self._request("grant", {}))


class NativeRouteOwner:
    def __init__(self, profile: Any, current_grant: Any) -> None:
        self.profile, self.current_grant = profile, current_grant
        self.route: Any = None

    def active(self) -> Any:
        if (
            self.route is None
            or self.route.last_proof is None
            or datetime.fromisoformat(self.route.last_proof["expiresAt"]) <= datetime.now(UTC)
        ):
            raise ScopeDeniedError("A current connected native route is required")
        return self.route

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        OutcomeUnknown = native_client("remote_rpc").OutcomeUnknown

        if (
            set(request)
            != {
                "profile",
                "nonce",
                "profileSha256",
                "workspaceId",
                "principalId",
                "operation",
                "params",
            }
            or request["profile"] != PROFILE
            or request["profileSha256"] != self.profile.sha256
            or request["workspaceId"] != str(self.profile.context.workspace_id)
            or request["principalId"] != str(self.profile.context.principal_id)
            or not isinstance(request["nonce"], str)
            or len(request["nonce"]) != 64
        ):
            raise ScopeDeniedError("Native broker request has changed its profile or scope")
        response = {
            "profile": PROFILE,
            "nonce": request["nonce"],
            "profileSha256": self.profile.sha256,
            "ok": False,
            "result": None,
            "error": "scope_denied",
        }
        try:
            operation, params = request["operation"], request["params"]
            if type(params) is not dict:
                raise ScopeDeniedError("Native broker parameters must be a bounded object")
            route = self.active()
            if operation in {"health", "status", "grant"} and not params:
                route.carrier.exchange("status")
                route.observe()
                result = (
                    route.last_proof
                    if operation == "status"
                    else (
                        self.current_grant().to_dict() if operation == "grant" else {"ready": True}
                    )
                )
            elif (
                operation == "call"
                and set(params) == {"method", "params"}
                and params["method"] in METHODS
            ):
                # Root reads current target authority for every effect call.
                grant = self.current_grant()
                if grant.revoked or grant.expires_at <= datetime.now(UTC):
                    route.call("authority.update", {"grant": grant.to_dict()})
                    raise ScopeDeniedError("Native remote control grant is revoked or expired")
                if params["method"] == "authority.update" and params["params"] != {
                    "grant": grant.to_dict()
                }:
                    raise ScopeDeniedError("A worker cannot replace authoritative target grants")
                result = route.call(params["method"], params["params"]).result
            else:
                raise ScopeDeniedError("Native broker operation is not installed")
            response.update(ok=True, result=result, error=None)
        except (OutcomeUnknown, IndeterminateExecutionError):
            response["error"] = "outcome_unknown"
        except Exception:
            # Never serialize native custody, DB or network exception text.
            pass
        return response

    def serve(self, stopped: Any, tick: Any) -> None:
        protocol = native_client("operator_protocol")
        receive, send = protocol.receive, protocol.send

        access = broker_access(self.profile.value)
        path = Path(self.profile.value["broker_socket"])
        if os.getuid() != 0:
            raise ScopeDeniedError("The native route broker requires the Root controller")
        info = root_path(path.parent)
        access.check_directory(info)
        if path.exists() or path.is_symlink():
            raise ScopeDeniedError(
                "Native route broker endpoint is already owned; reconcile its service"
            )
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(path))
            os.chown(path, 0, access.gid)
            path.chmod(access.socket_mode)
            owned = path.lstat()
            access.check_socket(owned)
            listener.listen(8)
            listener.settimeout(0.2)
            try:
                while not stopped.is_set():
                    tick()
                    try:
                        channel, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with channel:
                        channel.settimeout(20)
                        try:
                            _pid, uid, gid = peer_credentials(channel)
                            if not access.allows(uid, gid):
                                continue
                            request = receive(channel)
                            send(channel, self.handle(request))
                        except Exception:
                            continue
            finally:
                self.route = None
                current = path.lstat()
                if (current.st_dev, current.st_ino) == (owned.st_dev, owned.st_ino):
                    path.unlink()
