"""Real private Unix socket startup race; Xpra process creation is synthetic."""

import os
import socket
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.tools import native_gui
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


def status_record(root, name, value, mode=0o600):
    path = root / name
    path.write_bytes(value)
    path.chmod(mode)
    return path


def replace_status_during_readback(monkeypatch, selected, replacements):
    original = os.fstat
    inodes = {(path.stat().st_dev, path.stat().st_ino) for path in [selected, *replacements]}
    pending, calls = list(replacements), [0]

    def fstat(descriptor):
        value = original(descriptor)
        if (value.st_dev, value.st_ino) in inodes:
            calls[0] += 1
            if calls[0] % 2 == 0 and pending:
                pending.pop(0).replace(selected)
        return value

    monkeypatch.setattr(native_gui.os, "fstat", fstat)
    return calls


def test_atomic_status_refresh_reads_one_stable_owned_record(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacement = status_record(tmp_path, "next", b"refreshed")
    owner = selected.stat().st_uid
    calls = replace_status_during_readback(monkeypatch, selected, [replacement])
    assert native_gui.owned_bytes(selected, owner=owner, maximum=64) == b"refreshed"
    assert calls == [4]


def test_atomic_status_refresh_rechecks_protection_of_the_new_record(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacement = status_record(tmp_path, "exposed", b"refreshed", 0o644)
    owner = selected.stat().st_uid
    calls = replace_status_during_readback(monkeypatch, selected, [replacement])
    with pytest.raises(ScopeDeniedError, match="owner or bound changed"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [3]


def test_continuous_atomic_status_changes_fail_after_bounded_reads(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacements = [status_record(tmp_path, str(index), b"refreshed") for index in range(3)]
    owner = selected.stat().st_uid
    calls = replace_status_during_readback(monkeypatch, selected, replacements)
    with pytest.raises(ScopeDeniedError, match="changed while reading"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [6]


def replace_status_after_open(monkeypatch, selected, replacements):
    original = os.open
    pending, calls = list(replacements), [0]

    def opened(path, *args, **kwargs):
        descriptor = original(path, *args, **kwargs)
        if Path(path) == selected:
            calls[0] += 1
            if pending:
                pending.pop(0).replace(selected)
        return descriptor

    monkeypatch.setattr(native_gui.os, "open", opened)
    return calls


def test_atomic_status_refresh_before_first_fstat_reopens(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacement = status_record(tmp_path, "next", b"refreshed")
    owner = selected.stat().st_uid
    calls = replace_status_after_open(monkeypatch, selected, [replacement])
    assert native_gui.owned_bytes(selected, owner=owner, maximum=64) == b"refreshed"
    assert calls == [2]


def test_atomic_status_refresh_before_first_fstat_rechecks_mode(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacement = status_record(tmp_path, "exposed", b"refreshed", 0o644)
    owner = selected.stat().st_uid
    calls = replace_status_after_open(monkeypatch, selected, [replacement])
    with pytest.raises(ScopeDeniedError, match="owner or bound changed"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [2]


def test_atomic_status_refresh_before_first_fstat_stays_bounded(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    replacements = [status_record(tmp_path, str(index), b"refreshed") for index in range(3)]
    owner = selected.stat().st_uid
    calls = replace_status_after_open(monkeypatch, selected, replacements)
    with pytest.raises(ScopeDeniedError, match="changed while reading"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [3]


def test_linked_status_record_is_not_retried(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    os.link(selected, tmp_path / "hardlink")
    owner = selected.stat().st_uid
    calls = replace_status_after_open(monkeypatch, selected, [])
    with pytest.raises(ScopeDeniedError, match="owner or bound changed"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [1]


def test_atomic_status_refresh_before_first_fstat_rejects_symlink(tmp_path, monkeypatch):
    selected = status_record(tmp_path, "status", b"original")
    target = status_record(tmp_path, "target", b"refreshed")
    replacement = tmp_path / "redirect"
    replacement.symlink_to(target)
    owner = selected.stat().st_uid
    calls = replace_status_after_open(monkeypatch, selected, [replacement])
    with pytest.raises(ScopeDeniedError, match="redirected"):
        native_gui.owned_bytes(selected, owner=owner, maximum=64)
    assert calls == [1]
