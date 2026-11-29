"""Real private Unix socket startup race; Xpra process creation is synthetic."""

import socket
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.tools.native_gui_service import GuardedSession
from potbot.tools.xpra_seamless import XpraSeamlessSession, XpraSessionError

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux native display startup requires real AF_UNIX"
)


@pytest.fixture
def bound_display(monkeypatch):
    # Keep this owned socket path below the Unix address bound.
    with tempfile.TemporaryDirectory(prefix="px-") as selected:
        root = Path(selected)
        display = GuardedSession(
            root, ":410", root / "authority", profile=SimpleNamespace(), epoch="fixture"
        )
        display.startup_timeout = 2
        endpoint = root / "protocol"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(endpoint))
        state = {"exit": None, "stopped": 0}

        def started(self):
            self._process = SimpleNamespace(poll=lambda: state["exit"])

        def stop():
            state["stopped"] += 1
            display._process = None

        monkeypatch.setattr(XpraSeamlessSession, "start", started)
        monkeypatch.setattr(XpraSeamlessSession, "protocol_socket", property(lambda self: endpoint))
        monkeypatch.setattr(display, "stop", stop)
        try:
            yield display, listener, state, endpoint
        finally:
            listener.close()
            endpoint.unlink(missing_ok=True)


def test_private_xpra_socket_must_accept_before_native_start_returns(bound_display):
    display, listener, state, _endpoint = bound_display
    listening = threading.Event()

    def begin_listening():
        listener.listen(1)
        listening.set()

    deferred = threading.Timer(0.15, begin_listening)
    deferred.start()
    try:
        display.start()
        assert listening.is_set() and state["stopped"] == 0
        accepted, _peer = listener.accept()
        accepted.close()
    finally:
        deferred.cancel()
        deferred.join(1)
    assert not deferred.is_alive()


def test_a_bound_socket_without_a_listener_never_publishes_native_readiness(bound_display):
    display, _listener, state, endpoint = bound_display
    with pytest.raises(XpraSessionError, match="listener startup timed out"):
        display.start()
    assert state["stopped"] == 1 and endpoint.exists()


def test_xpra_exit_while_its_socket_is_bound_retires_the_original_start(bound_display):
    display, _listener, state, _endpoint = bound_display
    state["exit"] = 1
    with pytest.raises(XpraSessionError, match="exited before accepting"):
        display.start()
    assert state["stopped"] == 1
