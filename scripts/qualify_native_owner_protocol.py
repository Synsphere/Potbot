"""Actual Xpra wire-protocol fixture for the synthetic owner display only."""

from __future__ import annotations

import queue
import subprocess
import time
from pathlib import Path
from uuid import uuid4

_APP = """import sys
from pathlib import Path
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk
log = Path(sys.argv[1])
window = Gtk.Window(title="Potbot synthetic owner protocol fixture")
window.set_default_size(320, 160)
window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.KEY_PRESS_MASK)
window.connect("key-press-event", lambda _, event: record("key:" + str(event.keyval)))
box = Gtk.EventBox()
box.add(Gtk.Label(label="Synthetic click target"))
box.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
box.connect("button-press-event", lambda _, event: record("button:" + str(event.button)))
window.add(box)
def record(value):
    with log.open("a") as f:
        f.write(value + "\\n")
    return False
window.show_all()
Gtk.main()
"""


def exercise(view, lease, root: Path, evidence: dict):
    """Connect once to the claimed raw socket, map and draw, then verify input."""
    import xpra
    from xpra.net import compression, packet_encoding
    from xpra.net.bytestreams import SocketConnection
    from xpra.net.protocol.socket_handler import SocketProtocol
    from xpra.os_util import gi_import

    packet_encoding.init_all()
    compression.init_all()
    context = gi_import("GLib").MainContext.default()
    events = root / "fixture-input-events"
    events.touch(mode=0o600)
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(lease.root),
        "DISPLAY": f":{lease.display}",
        "XAUTHORITY": str(lease.authority),
        "GDK_BACKEND": "x11",
        "NO_AT_BRIDGE": "1",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
    }
    app = subprocess.Popen(
        (
            "/usr/bin/unshare",
            "--net",
            "--",
            "/usr/bin/python3",
            "-I",
            "-B",
            "-c",
            _APP,
            str(events),
        ),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=root,
        start_new_session=True,
        close_fds=True,
    )
    packets = queue.Queue(maxsize=256)
    outgoing = queue.Queue(maxsize=256)
    selected = None
    protocol = None
    phase = "client-init"

    def cleanup():
        if protocol is not None:
            protocol.close()
        if app.poll() is None:
            app.terminate()
            try:
                app.wait(timeout=3)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait(timeout=3)
        events.unlink(missing_ok=True)
        evidence["fixture_app_retired"] = app.poll() is not None

    def packet_source():
        try:
            packet = outgoing.get_nowait()
        except queue.Empty:
            return (), True, False
        return packet, True, not outgoing.empty()

    def send(packet):
        outgoing.put_nowait(packet)
        protocol.source_has_more()

    def drive(predicate, seconds=15):
        nonlocal selected
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            while not packets.empty():
                packet = packets.get_nowait()
                kind = str(packet[0])
                if kind == "hello":
                    evidence["protocol_hello"] = True
                elif kind == "new-window":
                    title = packet[6].get("title", packet[6].get(b"title", ""))
                    if isinstance(title, bytes):
                        title = title.decode("utf8")
                    if title == "Potbot synthetic owner protocol fixture":
                        selected = tuple(packet[1:6])
                        evidence["fixture_window_announced"] = True
                        send(["map-window", *selected, {}])
                elif kind == "draw":
                    if selected and packet[1] == selected[0]:
                        evidence["fixture_draw_received"] = packet[4] > 0 and packet[5] > 0
                    send(["damage-sequence", packet[8], packet[1], packet[4], packet[5], 0])
                elif kind in {"disconnect", "connection-lost", "invalid", "gibberish"}:
                    raise AssertionError(kind)
            if predicate():
                return
            if app.poll() is not None:
                raise AssertionError("fixture app exited")
            time.sleep(0.005)
        raise TimeoutError(phase)

    try:
        view.setblocking(True)
        connection = SocketConnection(
            view, view.getsockname(), view.getpeername(), "owner-fixture", "socket"
        )
        protocol = SocketProtocol(
            connection, lambda _, packet: packets.put_nowait(packet), packet_source
        )
        protocol.enable_encoder("rencodeplus")
        protocol.enable_compressor("none")
        protocol.max_packet_size = 8 * 1024**2
        protocol.start()
        phase = "hello-draw"
        send(
            [
                "hello",
                {
                    "version": xpra.__version__,
                    "uuid": uuid4().hex,
                    "client_type": "Python/OwnerFixture",
                    "windows": True,
                    "keyboard": True,
                    "mouse": True,
                    "readonly": False,
                    "desktop_size": (1024, 768),
                    "encoding": "rgb",
                    "encodings": ("rgb", "png"),
                    "encodings.core": ("rgb24", "rgb32", "png"),
                    "rgb_formats": ("RGB", "RGBA", "RGBX"),
                    "encoders": ("rencodeplus",),
                    "rencodeplus": True,
                    "compressors": (),
                    "keymap": {"layout": "us", "keycodes": ((97, "a", 38, 0, 0),)},
                    "wants": ("features", "display", "encodings"),
                    "aliases": {},
                },
            ]
        )
        drive(lambda: bool(evidence["protocol_hello"] and evidence["fixture_draw_received"]))
        wid, x, y, _, _ = selected
        phase = "keyboard"
        send(["focus", wid, []])
        for pressed in (True, False):
            send(["key-action", wid, "a", pressed, [], 97, "a", 38, 0])
        drive(lambda: events.read_text().splitlines() == ["key:97"], 5)
        evidence["fixture_key_verified"] = True
        phase = "pointer"
        for seq, pressed in enumerate((True, False), 1):
            send(
                [
                    "pointer-button",
                    0,
                    seq,
                    wid,
                    1,
                    pressed,
                    (x + 80, y + 70, 80, 70),
                    {"modifiers": [], "buttons": [1] if pressed else []},
                ]
            )
        drive(lambda: events.read_text().splitlines() == ["key:97", "button:1"], 5)
        evidence["fixture_click_verified"] = True
        return cleanup
    except Exception as error:
        evidence["protocol_failure"] = phase + ":" + type(error).__name__
        evidence["observed_fixture_events"] = events.read_text().splitlines()
        cleanup()
        raise
