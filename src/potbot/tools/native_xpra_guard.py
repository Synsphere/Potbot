"""Native Xpra policy adapter: view streams cannot close or signal applications.

Only a fresh Root-installed input lease enables input. Process termination is a
separate native-controller operation. This adapter targets pinned Xpra 6.5.6;
unknown dispatch hooks fail closed rather than providing an unrestricted stream.
"""

from __future__ import annotations

import argparse
import copy
import importlib
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

# The system Xpra interpreter imports its own Root-installed GTK/X11 packages.
# An explicit Root-installed entrypoint can also find its owning Potbot wheel;
# no current directory, user site or caller PYTHONPATH participates.
if __name__ == "__main__" and not __package__:
    installed = Path(__file__).resolve(strict=True).parents[2]
    for ancestor in (installed, *installed.parents):
        info = ancestor.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise SystemExit("Native Xpra requires its protected installed package")
    sys.path.insert(0, str(installed))

from potbot.domain.remote_provisioning import document
from potbot.tools.native_remote_services import canonical, digest, identifier, protected

INPUT_PROFILE = "potbot.native-gui-input/1"
XPRA_VERSION = "6.5.6"
# Upstream aliases converge on these actual seamless handlers. Deny both even
# while input is leased: termination belongs to the Root application supervisor.
TERMINATION = ("_process_window_close", "_process_window_signal")
# Check at each UI handler, so an expired lease cannot ride
# a queued keyboard/pointer callback into a later main-loop iteration.
INPUT_HANDLERS = (
    "_process_key_action",
    "_process_keyboard_event",
    "_process_key_repeat",
    "_process_keyboard_config",
    "_process_keymap_changed",
    "_process_layout_changed",
    "_process_window_focus",
    "_process_configure_window",
    "_process_pointer",
    "_process_pointer_position",
    "_process_button_action",
)
BLOCKED_PACKETS = frozenset(
    {
        "window-close",
        "close-window",
        "window-signal",
        "control-request",
        "command_request",
        "start-command",
        "shell",
        "shutdown-server",
        "exit-server",
    }
)


class NativeInputGate:
    def __init__(
        self,
        path: Path,
        *,
        workspace_id: str,
        node_id: str,
        gui_epoch: str,
        configuration_sha256: str,
        boot_id: str,
        reader: Callable[[Path], bytes] = protected,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.path = path
        self.workspace = identifier(workspace_id)
        self.node = identifier(node_id)
        self.epoch = identifier(gui_epoch)
        self.configuration = digest(configuration_sha256)
        self.boot = identifier(boot_id)
        self.reader, self.clock = reader, clock

    def allowed(self) -> bool:
        try:
            raw = self.reader(self.path)
            value = document(raw, 4096)
            fields = {
                "profile",
                "workspaceId",
                "nodeId",
                "guiEpoch",
                "configurationSha256",
                "kernelBootId",
                "streamId",
                "principalId",
                "grantId",
                "grantRevision",
                "grantSha256",
                "issuedAt",
                "expiresAt",
                "permission",
            }
            if (
                set(value) != fields
                or canonical(value) != raw
                or value["profile"] != INPUT_PROFILE
                or value["workspaceId"] != self.workspace
                or value["nodeId"] != self.node
                or value["guiEpoch"] != self.epoch
                or value["kernelBootId"] != self.boot
                or value["configurationSha256"] != self.configuration
                or value["permission"] != "apps.input"
                or type(value["grantRevision"]) is not int
                or value["grantRevision"] < 1
            ):
                return False
            for key in ("streamId", "principalId", "grantId"):
                identifier(value[key])
            digest(value["grantSha256"])
            issued, expires = (
                datetime.fromisoformat(value[key]) for key in ("issuedAt", "expiresAt")
            )
            return (
                issued.utcoffset() is not None
                and expires.utcoffset() is not None
                and 0 < (expires - issued).total_seconds() <= 30
                and issued <= self.clock() < expires
            )
        except Exception:
            # Missing, expired or redirected authority always means view only.
            return False


def install_guard(
    server_class: Any,
    gate: NativeInputGate,
    *,
    schedule: Callable[[Callable[[], bool]], Any] | None = None,
) -> None:
    if getattr(server_class, "_potbot_native_guard", False):
        raise ValueError("Native Xpra guard already installed")
    required = (
        "process_packet",
        "clear_keys_pressed",
        *TERMINATION,
        "_process_key_action",
        "_process_keyboard_event",
        "_process_window_focus",
    )
    if any(not callable(getattr(server_class, name, None)) for name in required):
        raise ValueError("Pinned native Xpra dispatch hooks are unavailable")

    def update(server: Any) -> bool:
        admitted = gate.allowed()
        if not admitted and not server.readonly:
            # Release server-side repeats/held modifiers before fencing input.
            server.clear_keys_pressed()
        server.readonly = not admitted
        return admitted

    original_init = server_class.__init__

    def initialize(server: Any, *args: Any, **kwargs: Any) -> None:
        original_init(server, *args, **kwargs)
        server.readonly = True
        if schedule is not None:

            def watchdog() -> bool:
                update(server)
                return True

            schedule(watchdog)

    server_class.__init__ = initialize

    def deny(_server: Any, *_args: Any, **_kwargs: Any) -> None:
        return None

    original_dispatch = server_class.process_packet

    def dispatch(server: Any, proto: Any, packet: Any) -> Any:
        # Xpra dispatch runs on its parser thread. X11 key release belongs to
        # the UI handlers and the main-loop watchdog, never this thread.
        if packet and packet[0] in BLOCKED_PACKETS:
            return None
        return original_dispatch(server, proto, packet)

    server_class.process_packet = dispatch
    for name in TERMINATION:
        setattr(server_class, name, deny)
    for name in INPUT_HANDLERS:
        original = getattr(server_class, name, None)
        if not callable(original):
            continue

        def guarded(server: Any, *args: Any, _method: Any = original, **kwargs: Any) -> Any:
            if update(server):
                return _method(server, *args, **kwargs)
            return None

        setattr(server_class, name, guarded)
    server_class._potbot_native_guard = True


def install_websocket_compatibility(protocol_class: Any, pong: Callable[[Any], bytes]) -> None:
    """Correct pinned 6.5.6's reversed raw_write arguments for a WebSocket pong.

    Upstream protocol.py passes the packet label where SocketProtocol expects
    byte items. Keep ordinary keepalive and the maintained frame encoder.
    """
    if getattr(protocol_class, "_potbot_pong_compatibility", False):
        raise ValueError("Native WebSocket compatibility already installed")
    if any(
        not callable(getattr(protocol_class, name, None))
        for name in ("_process_ws_ping", "raw_write")
    ):
        raise ValueError("Pinned native WebSocket hooks are unavailable")

    def reply(protocol: Any, payload: Any) -> None:
        with protocol._write_lock:
            protocol.raw_write((pong(payload),), packet_type="ws-pong")

    protocol_class._process_ws_ping = reply
    protocol_class._potbot_pong_compatibility = True


def configure_native_features(
    features: Any, gate: NativeInputGate, schedule: Callable[[Callable[[], bool]], Any]
) -> Callable[[], bool]:
    """Install hooks after pinned Xpra selects its dynamic server mixins."""
    original = features.set_server_features
    installed = False

    def select(options: Any, mode: str) -> None:
        nonlocal installed
        if (
            installed
            or mode != "seamless"
            or options.backend != "x11"
            or options.readonly is not True
        ):
            raise ValueError("Native Xpra needs one original read-only X11 server")
        # In 6.5.6, --readonly disables keyboard/pointer modules altogether.
        # Keep those handlers available for later Root leases using a feature
        # selection copy. The REAL startup options stay read-only throughout.
        selected = copy.copy(options)
        selected.readonly = False
        # Pinned 6.5.6 needs command-registration helpers during setup and the
        # mmap exception type during window encoding, even with both protocols
        # disabled. Load only these helpers before parent-package blocking.
        # No control subsystem or mmap connection handler is enabled.
        for helper in ("xpra.net.control.common", "xpra.net.mmap.common"):
            importlib.import_module(helper)
        original(selected, mode)
        if not all(
            getattr(features, name, False) is True for name in ("keyboard", "pointer", "window")
        ) or any(
            getattr(features, name, True) is not False
            for name in (
                "control",
                "shell",
                "command",
                "clipboard",
                "file",
                "printer",
                "dbus",
                "notification",
                "mmap",
                "ssh",
            )
        ):
            raise ValueError("Native Xpra features differ from the guarded installation")
        # Importing ServerBase before this point eagerly loads disabled or
        # absent optional modules and freezes an incorrect mixin hierarchy.
        server_class = importlib.import_module("xpra.x11.server.seamless").SeamlessServer
        install_guard(server_class, gate, schedule=schedule)
        installed = True

    features.set_server_features = select
    return lambda: installed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-state", type=Path, required=True)
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--gui-epoch", required=True)
    parser.add_argument("--configuration-sha256", required=True)
    parser.add_argument("xpra", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.getuid() == 0:
            raise ValueError("Native Xpra requires its separate non-root display account")
        if not args.input_state.is_absolute():
            raise ValueError("Native input state must have an installed absolute path")
        selected = args.xpra[1:] if args.xpra[:1] == ["--"] else args.xpra
        if not selected or selected[0] != "seamless":
            raise ValueError("Only the installed seamless Xpra server is admitted")
        required = {
            "--control=no",
            "--commands=no",
            "--dbus=no",
            "--notifications=no",
            "--mmap=no",
            "--ssh=no",
            "--shell=no",
            "--start-new-commands=no",
            "--dbus-control=no",
            "--clipboard=no",
            "--printing=no",
            "--file-transfer=no",
            "--readonly=yes",
            "--xvfb=Xdummy",
            "--socket-permissions=600",
        }
        if not required <= set(selected) or any(
            [item for item in selected if item.split("=", 1)[0] == option.split("=", 1)[0]]
            != [option]
            for option in required
        ):
            raise ValueError("Native Xpra service controls are incomplete")
        os.environ["XPRA_CLIENT_CAN_SHUTDOWN"] = "0"
        xpra = importlib.import_module("xpra")

        if xpra.__version__ != XPRA_VERSION:
            raise ValueError("Native Xpra installation differs from its pinned adapter")
        xpra_main = importlib.import_module("xpra.scripts.main").main
        websocket = importlib.import_module("xpra.net.websockets.protocol")
        header = importlib.import_module("xpra.net.websockets.header")
        opcode = importlib.import_module("xpra.net.websockets.common").OPCODE
        install_websocket_compatibility(
            websocket.WebSocketProtocol,
            lambda payload: header.encode_hybi_header(opcode.PONG, len(payload)) + bytes(payload),
        )

        gate = NativeInputGate(
            args.input_state,
            workspace_id=args.workspace_id,
            node_id=args.node_id,
            gui_epoch=args.gui_epoch,
            configuration_sha256=args.configuration_sha256,
            boot_id=str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip())),
        )
        GLib = importlib.import_module("xpra.os_util").gi_import("GLib")
        installed = configure_native_features(
            importlib.import_module("xpra.server.features"),
            gate,
            lambda callback: GLib.timeout_add(25, callback),
        )
        result = int(xpra_main("xpra", ["xpra", *selected]))
        return result if installed() else 1
    except Exception:
        print(
            "Native Xpra refused; reconcile the installed profile and input authority",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
