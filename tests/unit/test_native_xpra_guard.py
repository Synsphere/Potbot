"""Native Xpra permission dispatch using synthetic server hooks and Root records."""

import copy
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.tools.native_remote_services import canonical
from potbot.tools.native_xpra_guard import INPUT_PROFILE, NativeInputGate, install_guard


@pytest.fixture
def display():
    now = datetime.now(UTC)
    selected = {
        "profile": INPUT_PROFILE,
        "workspaceId": str(uuid4()),
        "nodeId": str(uuid4()),
        "guiEpoch": str(uuid4()),
        "configurationSha256": "12" * 32,
        "kernelBootId": str(uuid4()),
        "streamId": str(uuid4()),
        "principalId": str(uuid4()),
        "grantId": str(uuid4()),
        "grantRevision": 1,
        "grantSha256": "34" * 32,
        "permission": "apps.input",
        "issuedAt": now.isoformat(),
        "expiresAt": (now + timedelta(seconds=25)).isoformat(),
    }
    state = {"value": None, "now": now}
    gate = NativeInputGate(
        Path.cwd() / "input-fixture.json",
        workspace_id=selected["workspaceId"],
        node_id=selected["nodeId"],
        gui_epoch=selected["guiEpoch"],
        configuration_sha256=selected["configurationSha256"],
        boot_id=selected["kernelBootId"],
        reader=lambda path: canonical(state["value"]),
        clock=lambda: state["now"],
    )

    class Server:
        def __init__(self):
            self.readonly = False
            self.events, self.pending = [], []
            self.cleared = 0

        def clear_keys_pressed(self):
            assert threading.current_thread() is threading.main_thread()
            assert not self.readonly
            self.cleared += 1

        def _process_key_action(self, proto, packet):
            self.events.append("key")

        def _process_keyboard_event(self, proto, packet):
            self.events.append("keyboard")

        def _process_window_focus(self, proto, packet):
            self.events.append("focus")

        def _process_window_close(self, proto, packet):
            pytest.fail("raw close reached the native application")

        def _process_window_signal(self, proto, packet):
            pytest.fail("raw signal reached the native application")

        def process_packet(self, proto, packet):
            if packet[0] == "deferred-key":
                self.pending.append(lambda: self._process_key_action(proto, packet))
            elif packet[0] == "key-action":
                self._process_key_action(proto, packet)
            else:
                self.events.append(packet[0])

    timers = []
    install_guard(Server, gate, schedule=timers.append)
    server = Server()
    assert server.readonly and len(timers) == 1
    return server, selected, state, gate, timers[0], Server


def test_viewer_cannot_type_close_signal_or_control_the_server(display):
    server, _selected, _state, gate, _watchdog, _class = display
    assert not gate.allowed()
    server.process_packet(None, ["key-action"])
    server.process_packet(None, ["window-close"])
    server.process_packet(None, ["control-request"])
    server._process_window_close(None, ["legacy-close-alias"])
    server._process_window_signal(None, ["legacy-signal-alias"])
    server.process_packet(None, ["buffer-refresh"])
    assert server.events == ["buffer-refresh"]


def test_input_lease_expires_without_another_packet_and_queued_input_is_fenced(display):
    server, selected, state, gate, watchdog, _class = display
    state["value"] = copy.deepcopy(selected)
    assert gate.allowed()
    server.process_packet(None, ["key-action"])
    server.process_packet(None, ["deferred-key"])
    assert server.events == ["key"] and not server.readonly
    state["now"] += timedelta(seconds=26)
    assert watchdog() is True and server.readonly and server.cleared == 1
    server.pending.pop()()
    assert server.events == ["key"] and server.cleared == 1


def test_termination_remains_separate_even_with_input_permission(display):
    server, selected, state, _gate, _watchdog, _class = display
    state["value"] = selected
    server.process_packet(None, ["key-action"])
    assert server.events == ["key"]
    server._process_window_close(None, ["window-close"])
    server._process_window_signal(None, ["window-signal"])
    server.process_packet(None, ["shutdown-server"])
    assert server.events == ["key"]


@pytest.mark.parametrize(
    "field",
    [
        "workspaceId",
        "nodeId",
        "guiEpoch",
        "kernelBootId",
        "configurationSha256",
        "permission",
        "grantRevision",
    ],
)
def test_other_scope_epoch_permission_or_unbounded_input_never_enables_input(display, field):
    server, selected, state, gate, watchdog, _class = display
    changed = copy.deepcopy(selected)
    changed[field] = True if field == "grantRevision" else "foreign"
    state["value"] = changed
    assert not gate.allowed()
    watchdog()
    server.process_packet(None, ["key-action"])
    assert server.events == [] and server.readonly


def test_unknown_or_duplicate_xpra_hooks_fail_closed(display):
    _server, _selected, _state, gate, _watchdog, server_class = display
    with pytest.raises(ValueError, match="already installed"):
        install_guard(server_class, gate)
    with pytest.raises(ValueError, match="unavailable"):
        install_guard(type("Unrecognized", (), {}), gate)


def test_feature_selection_precedes_guard_import_and_never_changes_readonly_startup(
    display, monkeypatch
):
    from potbot.tools import native_xpra_guard as implementation

    _server, _selected, _state, gate, _watchdog, _class = display
    events = []
    options = SimpleNamespace(readonly=True, backend="x11")
    features = SimpleNamespace(
        **{
            name: False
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
        }
    )

    def select(selected, mode):
        assert selected is not options and selected.readonly is False and options.readonly is True
        assert mode == "seamless"
        features.keyboard = features.pointer = features.window = True
        assert events == ["control-helper", "mmap-helper"]
        events.append("features")

    features.set_server_features = select
    original_import = implementation.importlib.import_module

    def imported(name, package=None):
        if name == "xpra.net.control.common":
            assert events == []
            events.append("control-helper")
            return SimpleNamespace()
        if name == "xpra.net.mmap.common":
            assert events == ["control-helper"]
            events.append("mmap-helper")
            return SimpleNamespace()
        if name != "xpra.x11.server.seamless":
            return original_import(name, package)
        assert events == ["control-helper", "mmap-helper", "features"]
        events.append("class")
        return SimpleNamespace(SeamlessServer=object)

    monkeypatch.setattr(implementation.importlib, "import_module", imported)
    monkeypatch.setattr(
        implementation, "install_guard", lambda *args, **kwargs: events.append("guard")
    )
    ready = implementation.configure_native_features(features, gate, lambda callback: None)
    assert events == [] and not ready()
    features.set_server_features(options, "seamless")
    assert ready() and options.readonly is True
    assert events == ["control-helper", "mmap-helper", "features", "class", "guard"]
    assert features.control is False and features.mmap is False
    with pytest.raises(ValueError):
        features.set_server_features(options, "seamless")


@pytest.mark.parametrize("unsafe", ["readwrite_startup", "control_enabled", "mmap_enabled"])
def test_unrestricted_startup_or_unexpected_feature_cannot_install_the_server(
    display, monkeypatch, unsafe
):
    from potbot.tools import native_xpra_guard as implementation

    _server, _selected, _state, gate, _watchdog, _class = display
    features = SimpleNamespace(
        keyboard=True,
        pointer=True,
        window=True,
        **{
            name: False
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
        },
    )
    features.set_server_features = lambda selected, mode: setattr(
        features, "mmap" if unsafe == "mmap_enabled" else "control", True
    )
    monkeypatch.setattr(implementation.importlib, "import_module", lambda name: SimpleNamespace())
    ready = implementation.configure_native_features(features, gate, lambda callback: None)
    with pytest.raises(ValueError):
        features.set_server_features(
            SimpleNamespace(readonly=unsafe != "readwrite_startup", backend="x11"), "seamless"
        )
    assert not ready()


def test_parser_packets_never_release_x11_keys_outside_the_main_loop(display):
    server, selected, state, _gate, watchdog, _class = display
    state["value"] = selected
    server.process_packet(None, ["key-action"])
    assert not server.readonly
    state["now"] += timedelta(seconds=26)
    errors = []

    def parse():
        try:
            server.process_packet(None, ["buffer-refresh"])
        except Exception as error:
            errors.append(error)

    parser = threading.Thread(target=parse)
    parser.start()
    parser.join(2)
    assert not parser.is_alive() and not errors
    assert server.cleared == 0
    watchdog()
    assert server.readonly and server.cleared == 1


def test_pinned_websocket_pong_keeps_byte_items_separate_from_packet_label():
    from potbot.tools.native_xpra_guard import install_websocket_compatibility

    class Protocol:
        def __init__(self):
            self._write_lock = threading.Lock()
            self.written = []

        def raw_write(self, items, packet_type=""):
            assert self._write_lock.locked()
            self.written.append((items, packet_type))

        def _process_ws_ping(self, payload):
            pytest.fail("Pinned reversed raw_write call must not run")

    install_websocket_compatibility(Protocol, lambda payload: b"pong:" + bytes(payload))
    protocol = Protocol()
    protocol._process_ws_ping(memoryview(b"fresh-challenge"))
    assert protocol.written == [((b"pong:fresh-challenge",), "ws-pong")]
    with pytest.raises(ValueError, match="already installed"):
        install_websocket_compatibility(Protocol, bytes)


def test_unknown_websocket_hooks_refuse_compatibility_installation():
    from potbot.tools.native_xpra_guard import install_websocket_compatibility

    with pytest.raises(ValueError, match="unavailable"):
        install_websocket_compatibility(type("Unknown", (), {}), bytes)
