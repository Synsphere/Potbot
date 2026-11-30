"""One leased viewer relaying opaque Xpra bytes over the native Syn channel.

The pinned server guard enforces input and forbids protocol-level termination.
Small fixed chunks preserve Syn's existing packet bound. A missing exchange
reply closes the viewer; input is never replayed on a new connection.
"""

from __future__ import annotations

import base64
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.native_gui import NativeGui
from potbot.tools.native_remote_services import identifier

MAX_SEND = 2048
MAX_RECEIVE = 4096


class NativeGuiStream:
    def __init__(self, display: NativeGui, authorize: Any) -> None:
        self.display, self.authorize = display, authorize
        self.stream: dict[str, Any] | None = None
        display.clear_input()

    @property
    def active(self) -> bool:
        return self.stream is not None

    def public(self) -> dict[str, Any]:
        state = self.stream
        if state is None:
            raise ScopeDeniedError("No original native application viewer is attached")
        return {
            "streamId": state["id"],
            "guiEpoch": state["gui"]["guiEpoch"],
            "sequence": state["sequence"],
            "viewOnly": state["input"] is None,
            "expiresAt": state["lease"]["expiresAt"],
        }

    def open(self, stream_id: str, epoch: str, lease: Any) -> dict[str, Any]:
        identifier(stream_id)
        identifier(epoch)
        self.authorize(lease, "apps.view")
        self.tick()
        if self.stream is not None:
            if (
                self.stream["id"] == stream_id
                and self.stream["gui"]["guiEpoch"] == epoch
                and self._same_actor(lease)
            ):
                return self.public()
            raise ScopeDeniedError("Another viewer owns the original native GUI stream")
        gui = self.display.snapshot()
        if gui["guiEpoch"] != epoch:
            raise ScopeDeniedError("The display restarted; refresh before attaching")
        self.display.clear_input()
        from websockets.sync.client import unix_connect

        from potbot.syn_release.native_client import native_client

        socket = Path(gui["socket"])
        before = socket.lstat()
        upstream = unix_connect(
            str(socket),
            uri="ws://localhost/",
            subprotocols=["binary"],
            open_timeout=3,
            close_timeout=1,
            max_size=8 * 1024**2,
            max_queue=4,
            compression=None,
            proxy=None,
        )
        try:
            after = socket.lstat()
            if (
                native_client("operator_protocol").peer_uid(upstream.socket)
                != self.display.profile.value["uid"]
                or (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
                or self.display.snapshot()["guiEpoch"] != epoch
            ):
                raise ScopeDeniedError("The private native display endpoint changed")
            # A fresh protocol pong qualifies this authenticated local socket,
            # including the pinned server's keepalive compatibility adapter.
            if not upstream.ping(secrets.token_bytes(16)).wait(3):
                raise ScopeDeniedError("The private native display did not answer its challenge")
        except Exception:
            upstream.close()
            raise
        self.stream = {
            "id": stream_id,
            "gui": gui,
            "lease": dict(lease),
            "input": None,
            "sequence": 0,
            "upstream": upstream,
            "pending": b"",
        }
        return self.public()

    def _same_actor(self, lease: Any) -> bool:
        return bool(
            self.stream is not None
            and all(
                self.stream["lease"][key] == lease[key]
                for key in (
                    "principalId",
                    "grantId",
                    "grantRevision",
                    "revocationGeneration",
                    "grantSha256",
                )
            )
        )

    def _input(self, lease: Any) -> None:
        state = self.stream
        assert state is not None
        if lease is None:
            if state["input"] is not None:
                self.display.clear_input()
                state["input"] = None
            return
        self.authorize(lease, "apps.input")
        if lease == state["input"]:
            return
        if not self._same_actor(lease):
            raise ScopeDeniedError("Input and view must belong to the same current direct grant")
        value = {
            "profile": "potbot.native-gui-input/1",
            "workspaceId": state["gui"]["workspaceId"],
            "nodeId": state["gui"]["nodeId"],
            "guiEpoch": state["gui"]["guiEpoch"],
            "kernelBootId": state["gui"]["kernelBootId"],
            "configurationSha256": self.display.profile.sha256,
            "streamId": state["id"],
            **{
                key: lease[key]
                for key in (
                    "principalId",
                    "grantId",
                    "grantRevision",
                    "grantSha256",
                    "issuedAt",
                    "expiresAt",
                )
            },
            "permission": "apps.input",
        }
        # Input cannot outlive the viewer's independently checked view lease.
        if datetime.fromisoformat(value["expiresAt"]) > datetime.fromisoformat(
            state["lease"]["expiresAt"]
        ):
            value["expiresAt"] = state["lease"]["expiresAt"]
        self.display.install_input(value)
        state["input"] = dict(lease)

    def input(self, params: dict[str, Any]) -> dict[str, Any]:
        if set(params) != {"streamId", "lease", "inputLease"}:
            raise ScopeDeniedError("Native input needs the original viewer and separate permission")
        self.authorize(params["lease"], "apps.view")
        self.tick()
        state = self.stream
        if (
            state is None
            or state["id"] != params["streamId"]
            or not self._same_actor(params["lease"])
        ):
            raise ScopeDeniedError("Native input belongs to another viewer")
        state["lease"] = dict(params["lease"])
        self._input(params["inputLease"])
        return self.public()

    def exchange(self, params: dict[str, Any]) -> dict[str, Any]:
        if set(params) != {"streamId", "sequence", "lease", "inputLease", "data"}:
            raise ScopeDeniedError("Native viewer exchange has an invalid envelope")
        self.authorize(params["lease"], "apps.view")
        self.tick()
        state = self.stream
        if (
            state is None
            or state["id"] != params["streamId"]
            or not self._same_actor(params["lease"])
            or type(params["sequence"]) is not int
            or params["sequence"] != state["sequence"] + 1
            or not isinstance(params["data"], str)
            or len(params["data"]) > 4 * ((MAX_SEND + 2) // 3)
        ):
            raise ScopeDeniedError("Native viewer changed its original stream or sequence")
        raw = base64.b64decode(params["data"], validate=True)
        if len(raw) > MAX_SEND:
            raise ScopeDeniedError("Native viewer input chunk exceeds its bound")
        try:
            state["lease"] = dict(params["lease"])
            self._input(params["inputLease"])
            if raw:
                state["upstream"].send(raw)
            if not state["pending"]:
                try:
                    pending = state["upstream"].recv(timeout=0.001)
                except TimeoutError:
                    pending = b""
                if not isinstance(pending, bytes) or len(pending) > 8 * 1024**2:
                    raise StateMismatchError("Native Xpra stream is not bounded binary data")
                state["pending"] = pending
            reply, state["pending"] = state["pending"][:MAX_RECEIVE], state["pending"][MAX_RECEIVE:]
            state["sequence"] = params["sequence"]
            return {
                **self.public(),
                "data": base64.b64encode(reply).decode("ascii"),
                "more": bool(state["pending"]),
            }
        except Exception:
            self.fence()
            raise

    def close(self, stream_id: str, lease: Any) -> dict[str, Any]:
        self.authorize(lease, "apps.view")
        state = self.stream
        if state is not None and (state["id"] != stream_id or not self._same_actor(lease)):
            raise ScopeDeniedError("Detach belongs to another original viewer")
        self.fence()
        return {
            "streamId": identifier(stream_id),
            "state": "detached",
            "applicationsStopped": False,
        }

    def tick(self) -> None:
        state = self.stream
        if state is None:
            return
        try:
            self.authorize(state["lease"], "apps.view")
            if self.display.snapshot()["guiEpoch"] != state["gui"]["guiEpoch"]:
                raise ScopeDeniedError("The native display restarted")
        except Exception:
            self.fence()
            return
        if state["input"] is not None:
            try:
                self.authorize(state["input"], "apps.input")
            except Exception:
                self.display.clear_input()
                state["input"] = None

    def fence(self) -> None:
        self.display.clear_input()
        state, self.stream = self.stream, None
        if state is not None:
            state["upstream"].close()
