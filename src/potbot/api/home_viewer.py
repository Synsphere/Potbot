"""Home's read-only Qt panes use the same pinned Xpra decoder as remote windows."""

from __future__ import annotations

import re
import secrets
import threading
from typing import Any

from potbot.api.native_applications import Applications, require
from potbot.api.workbench_transport import workbench_request
from potbot.desktop_remote_viewer import create_window_stream
from potbot.desktop_remote_viewer_server import ViewerServer
from potbot.desktop_settings_client import _json
from potbot.desktop_state import WEB_UI_URL, XPRA_PORT
from potbot.domain.operation_workbench import canonical_uuid

LIMIT = 8 * 1024**2


def home_ticket(service: Applications, workspace: str) -> str:
    require(service.workspace() == workspace)
    status, raw = workbench_request(
        service.transport,
        "POST",
        WEB_UI_URL + "/api/ui/xpra/ticket",
        {
            "X-Potbot-Workspace": str(canonical_uuid(workspace)),
            "Origin": WEB_UI_URL,
            "Accept": "application/json",
        },
        b"",
        response_limit=4096,
    )
    require(status == 200)
    info = _json(raw, response_limit=4096)
    require(
        isinstance(info, dict)
        and info.get("workspaceId") == workspace
        and service.workspace() == workspace
        and info.get("expiresInSeconds") == 30
        and info.get("transport") == "xpra-native-binary"
    )
    url = info.get("wsUrl")
    endpoint = f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/ws?ticket="
    require(
        isinstance(url, str)
        and re.fullmatch(re.escape(endpoint) + r"[A-Za-z0-9_-]{43}", url) is not None
    )
    return str(url)


def forward(source: Any, destination: Any, stopped: threading.Event) -> None:
    try:
        for packet in source:
            if stopped.is_set() or not isinstance(packet, bytes) or len(packet) > LIMIT:
                break
            destination.send(packet)
    except Exception:
        # Connection errors may include the private endpoint.
        pass
    finally:
        destination.close()


class HomeServer(ViewerServer):
    """Only Python receives the upstream ticket. No RPC or application mutation on close."""

    def __init__(self, *, service: Applications, workspace: str, **kwargs: Any):
        self.service = service
        self.workspace = workspace
        self.connected = threading.Event()
        super().__init__(**kwargs)

    def ticket_url(self) -> str:
        return home_ticket(self.service, self.workspace)

    def on_connected(self) -> None:
        pass

    def handle(self, channel: Any) -> None:
        from websockets.sync.client import connect
        from websockets.typing import Origin, Subprotocol

        self.connection = channel
        try:
            if self.stopped.is_set():
                return
            url = self.ticket_url()
            if self.stopped.is_set():
                return
            with connect(
                url,
                origin=Origin(WEB_UI_URL),
                proxy=None,
                subprotocols=[Subprotocol("binary")],
                compression=None,
                max_size=LIMIT,
                max_queue=4,
                open_timeout=10,
                close_timeout=1,
            ) as upstream:
                require(
                    upstream.subprotocol == "binary" and self.service.workspace() == self.workspace
                )
                if self.stopped.is_set():
                    return
                self.connected.set()
                self.on_connected()
                sender = threading.Thread(
                    target=forward, args=(channel, upstream, self.stopped), daemon=True
                )
                sender.start()
                forward(upstream, channel, self.stopped)
        except Exception:
            pass
        finally:
            self.connected.clear()
            self.changed(False)
            self.connection = None
            self.stopped.set()
            channel.close()
            self.request_shutdown()
            self.retired.set()
            self.lost()


def open_home(parent: Any, service: Applications, workspace: str) -> Any:
    epoch = secrets.token_hex(16)

    def factory(**kwargs: Any) -> HomeServer:
        return HomeServer(service=service, workspace=workspace, **kwargs)

    return create_window_stream(
        parent, workspace, "Home", epoch, factory, lambda: (None, {"guiEpoch": epoch})
    )


def open_private_approval(parent: Any, service: Any, workspace: str, row: Any) -> Any:
    require(row.kind == "browser.private_signin")
    return _open_approval_view(parent, service, workspace, row, native=False)


def open_native_owner_approval(parent: Any, service: Any, workspace: str, row: Any) -> Any:
    require(row.kind == "browser.native_owner")
    return _open_approval_view(parent, service, workspace, row, native=True)


def _open_approval_view(
    parent: Any, service: Any, workspace: str, row: Any, *, native: bool
) -> Any:
    """Use the existing offline Qt decoder on an exact private agent stream.

    Ticket acquisition happens after native Qt decoder setup; both capabilities
    stay in Python, and the decoder receives only its local frame relay.
    """
    epoch = secrets.token_hex(16)

    class PrivateServer(HomeServer):
        private_ticket: Any = None

        def ticket_url(self) -> str:
            require(self.private_ticket is not None)
            return str(self.private_ticket.url)

        def on_connected(self) -> None:
            require(self.private_ticket is not None)
            self.input_enabled = self.private_ticket.owner_control is True
            self.changed(self.input_enabled)

    server: Any = None

    def factory(**kwargs: Any) -> PrivateServer:
        nonlocal server
        server = PrivateServer(service=service, workspace=workspace, **kwargs)
        return server

    def open_stream() -> tuple[Any, dict[str, Any]]:
        server.private_ticket = (
            service.open_native(workspace, row, confirmed=True)
            if native
            else service.open(workspace, row, confirmed=True)
        )
        return None, {"guiEpoch": epoch}

    return create_window_stream(parent, workspace, "Private sign-in", epoch, factory, open_stream)
