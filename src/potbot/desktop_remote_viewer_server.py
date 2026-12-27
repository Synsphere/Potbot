"""Offline native-viewer assets and one private loopback Xpra WebSocket.

Home credentials stay in Python. JavaScript receives a one-use loopback ticket
for the original viewer and public node labels. No URL from an application is
fetched, and no SSH tunnel or desktop screenshot is used.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import secrets
import threading
import time
import zipfile
from importlib.resources import files
from queue import Empty, SimpleQueue
from typing import Any
from urllib.parse import urlsplit

from potbot.desktop_settings_client import NativeSettingsError

BUNDLE_SHA256 = "81024a651c965e56c0e7e44bd99b255f88fcbd4b8b8b9879a0a59f30def7da60"


class ViewerAssets:
    def __init__(self) -> None:
        raw = files("potbot").joinpath("desktop_assets/xpra-html5.zip").read_bytes()
        if hashlib.sha256(raw).hexdigest() != BUNDLE_SHA256:
            raise NativeSettingsError("configuration")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            metadata = json.loads(archive.read("manifest.json"))
            members = archive.infolist()
            if (
                len(members) > 200
                or sum(m.file_size for m in members) > 16 * 1024**2
                or set(archive.namelist()) != set(metadata["files"]) | {"manifest.json"}
                or len(set(archive.namelist())) != len(members)
            ):
                raise NativeSettingsError("configuration")
            self.assets = {name: archive.read(name) for name in metadata["files"]}
            if any(
                hashlib.sha256(self.assets[name]).hexdigest() != pin
                for name, pin in metadata["files"].items()
            ):
                raise NativeSettingsError("configuration")


class ViewerServer:
    def __init__(
        self, *, scope: str, changed: Any, lost: Any, assets: ViewerAssets | None = None
    ) -> None:
        from websockets.sync.server import serve
        from websockets.typing import Subprotocol

        self.assets = assets or ViewerAssets()
        self.scope, self.changed, self.lost = scope, changed, lost
        self.secret, self.ticket, self.channel = (
            secrets.token_urlsafe(32),
            secrets.token_urlsafe(32),
            secrets.token_hex(16),
        )
        self.stopped = threading.Event()
        self.controls: SimpleQueue[bool] = SimpleQueue()
        self.claim_lock = threading.Lock()
        self.shutdown_lock = threading.Lock()
        self.shutdown_thread: threading.Thread | None = None
        self.claimed = False
        self.detached = False
        self.retired = threading.Event()
        self.detach_thread: threading.Thread | None = None
        self.api: Any = None
        self.remote: dict[str, Any] | None = None
        self.input_enabled = False
        self.connection: Any = None
        self.server = serve(
            self.handle,
            "127.0.0.1",
            0,
            subprotocols=[Subprotocol("binary")],
            compression=None,
            process_request=self.request,
            open_timeout=5,
            close_timeout=1,
            max_size=8 * 1024**2,
            max_queue=4,
            ping_interval=None,
            server_header=None,
        )
        self.port = self.server.socket.getsockname()[1]
        self.origin = "http://127.0.0.1:" + str(self.port)
        self.thread = threading.Thread(
            target=self.server.serve_forever, name="potbot-native-viewer-assets", daemon=True
        )
        self.thread.start()

    @property
    def url(self) -> str:
        return self.origin + "/native/hub.html#" + self.secret

    def request(self, connection: Any, request: Any) -> Any:
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        def response(status: int, raw: bytes = b"", content_type: str = "text/plain") -> Any:
            return Response(
                status,
                "OK" if status == 200 else "Refused",
                Headers(
                    {
                        "Content-Type": content_type,
                        "Content-Length": str(len(raw)),
                        "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff",
                        "Referrer-Policy": "no-referrer",
                        "Cross-Origin-Resource-Policy": "same-origin",
                    }
                ),
                raw,
            )

        if self.stopped.is_set() or request.headers.get("host") != "127.0.0.1:" + str(self.port):
            return response(403)
        selected = urlsplit(request.path)
        if selected.path == "/v1/xpra/ws":
            if (
                selected.query != "ticket=" + self.ticket
                or request.headers.get("origin") != self.origin
                or self.remote is None
                or request.headers.get("upgrade", "").lower() != "websocket"
            ):
                return response(403)
            with self.claim_lock:
                if self.claimed:
                    return response(403)
                self.claimed = True
            return None
        if selected.query:
            # The decoder's own trusted index and native child window use
            # strict query parameters. They never select a filesystem path.
            allowed = (
                selected.path == "/xpra-html5/index.html" or selected.path == "/native/window.html"
            )
            if not allowed:
                return response(404)
        if selected.path == "/native/config/" + self.secret and not selected.query:
            if self.remote is None:
                return response(503)
            raw = json.dumps(
                {
                    "channel": self.channel,
                    "scope": self.scope,
                    "websocket": "ws://127.0.0.1:"
                    + str(self.port)
                    + "/v1/xpra/ws?ticket="
                    + self.ticket,
                }
            ).encode()
            return response(200, raw, "application/json")
        name = selected.path.removeprefix("/")
        asset = self.assets.assets.get(name)
        if asset is None or len(request.path) > 4096:
            return response(404)
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".js"):
            content_type = "text/javascript"
        return response(200, asset, content_type)

    def handle(self, channel: Any) -> None:
        remote = self.remote
        if remote is None or self.api is None:
            channel.close()
            return
        self.connection = channel
        pending = bytearray()
        sequence = 0
        try:
            while not self.stopped.is_set():
                at = time.monotonic()
                try:
                    enabled = self.controls.get_nowait()
                except Empty:
                    pass
                else:
                    result = self.api.viewer(
                        "input",
                        {
                            "streamId": remote["streamId"],
                            "token": remote["token"],
                            "enabled": enabled,
                        },
                    )
                    if result["guiEpoch"] != remote["guiEpoch"] or result["sequence"] != sequence:
                        raise NativeSettingsError("scope")
                    self.input_enabled = not result["viewOnly"]
                    self.changed(self.input_enabled)
                if not pending:
                    # Keep adjacent press/release packets together before a
                    # slow RPC. One WebSocket message per RPC can stretch a
                    # click into a held key. Preserve byte order and bounds;
                    # empty-message floods cannot postpone the exchange.
                    deadline = time.monotonic() + 0.002
                    for _ in range(32):
                        try:
                            value = channel.recv(
                                timeout=min(0.001, max(0, deadline - time.monotonic()))
                            )
                        except TimeoutError:
                            break
                        if not isinstance(value, bytes) or len(value) + len(pending) > 8 * 1024**2:
                            raise NativeSettingsError("invalid_response")
                        pending.extend(value)
                        if len(pending) >= 2048 or time.monotonic() >= deadline:
                            break
                data = bytes(pending[:2048])
                del pending[:2048]
                result = self.api.viewer(
                    "exchange",
                    {
                        "streamId": remote["streamId"],
                        "token": remote["token"],
                        "data": base64.b64encode(data).decode("ascii"),
                    },
                )
                if result["guiEpoch"] != remote["guiEpoch"] or result["sequence"] != sequence + 1:
                    raise NativeSettingsError("scope")
                sequence = result["sequence"]
                raw = base64.b64decode(result["data"], validate=True)
                if raw:
                    channel.send(raw)
                # 120 exchanges/s remains above the native 60 fps target and
                # keeps short RPC reply retention bounded. Slow transport is
                # reported by observed frame metrics, never disguised as 60 fps.
                self.stopped.wait(max(0, 1 / 120 - (time.monotonic() - at)))
        except Exception:
            pass
        finally:
            self.stopped.set()
            self.input_enabled = False
            self.changed(False)
            self.connection = None
            self.detach_original()
            try:
                channel.close()
            finally:
                self.request_shutdown()
                self.retired.set()
                self.lost()

    def detach_original(self) -> None:
        with self.claim_lock:
            if self.detached or self.remote is None or self.api is None:
                return
            self.detached = True
            remote = dict(self.remote)
        try:
            self.api.viewer("detach", {"streamId": remote["streamId"], "token": remote["token"]})
        except Exception:
            pass
        finally:
            self.retired.set()

    def request_shutdown(self) -> None:
        """Retire listener outside both its own handler and the Qt UI thread.

        Newer websockets sync shutdown joins connection handlers; invoking it
        from a handler can self-join and invoking it on the UI can deadlock
        a simultaneous disconnect. Fence immediately and retire once off-thread.
        """
        self.stopped.set()
        with self.shutdown_lock:
            if self.shutdown_thread is not None:
                return
            channel = self.connection

            def retire_listener() -> None:
                try:
                    if channel is not None:
                        channel.close()
                finally:
                    self.server.shutdown()

            self.shutdown_thread = threading.Thread(
                target=retire_listener, name="potbot-native-viewer-shutdown", daemon=True
            )
            self.shutdown_thread.start()

    def close(self) -> None:
        self.stopped.set()
        channel = self.connection
        self.request_shutdown()
        if channel is None and self.remote is not None and self.api is not None:
            # No browser ever claimed the ticket. Retire only the viewer on a
            # bounded background call; the application's process is untouched.
            self.detach_thread = threading.Thread(
                target=self.detach_original, name="potbot-native-viewer-detach", daemon=True
            )
            self.detach_thread.start()
