"""Test the owner display's exact command and fail-closed viewer contract."""

import socket
import threading
from pathlib import Path, PurePosixPath
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools import native_owner_display as module
from potbot.tools.native_owner_approvals import NativeOwnerScope


def scope() -> NativeOwnerScope:
    return NativeOwnerScope(
        WorkspaceContext(uuid4(), uuid4()),
        uuid4(),
        uuid4(),
        "a" * 64,
        "fixture.example",
        ("fixture.example",),
    )


def test_display_command_is_private_native_stream_only() -> None:
    argv = module.native_owner_display_command(PurePosixPath("/run/owner/session"), 950)
    assert argv[:5] == ("/usr/bin/unshare", "--net", "--", "/usr/bin/xpra", "seamless")
    assert "--html=off" in argv
    assert "--sharing=no" in argv and "--lock=yes" in argv and "--readonly=no" in argv
    assert "--socket-permissions=600" in argv
    assert "--bind=/run/owner/session/protocol.sock" in argv
    assert not any(arg.startswith(("--bind-tcp", "--bind-ws", "--bind-ssl")) for arg in argv)
    for capability in (
        "clipboard",
        "printing",
        "file-transfer",
        "notifications",
        "system-tray",
        "dbus-control",
    ):
        assert f"--{capability}=no" in argv
    with pytest.raises(ScopeDeniedError):
        module.native_owner_display_command(PurePosixPath("/run/owner/session"), 410)
    with pytest.raises(ScopeDeniedError):
        module.native_owner_display_command(PurePosixPath("/run/../other"), 950)


class FakeSocket:
    def __init__(self, events, *, fail=False):
        self.events, self.fail = events, fail

    def settimeout(self, timeout):
        pass

    def connect(self, path):
        self.events.append("connect")
        if self.fail:
            raise ConnectionRefusedError

    def shutdown(self, mode):
        assert mode == socket.SHUT_RDWR
        self.events.append("shutdown")

    def close(self):
        self.events.append("close")


def lease_fixture(monkeypatch, *, fail=False):
    events = []
    lease = object.__new__(module.NativeOwnerDisplayLease)
    lease._lock = threading.RLock()
    lease.scope = scope()
    lease._claimed = False
    lease._viewer = None
    lease._protocol = Path("synthetic.sock")
    lease._fenced = False
    lease._retired = False
    lease._process = None
    lease._dispatch_attempted = False
    lease._group_retired = False
    lease.display = 0
    lease._created_root = None
    lease._display_lock = None
    lease._resources = type(
        "Resources", (), {"retire": lambda self, **kw: events.append("retire") or True}
    )()
    monkeypatch.setattr(lease, "healthy", lambda: not lease._fenced)
    connection = FakeSocket(events, fail=fail)
    monkeypatch.setattr(module.socket, "AF_UNIX", getattr(socket, "AF_UNIX", 1), raising=False)
    monkeypatch.setattr(module.socket, "socket", lambda *args: connection)
    return lease, connection, events


def test_wrong_owner_and_repeat_lease_denied(monkeypatch):
    lease, connection, events = lease_fixture(monkeypatch)
    with pytest.raises(ScopeDeniedError):
        lease.claim_viewer(scope())
    assert not events and not lease._claimed
    assert lease.claim_viewer(lease.scope) is connection
    with pytest.raises(ScopeDeniedError):
        lease.claim_viewer(lease.scope)
    assert events == ["connect"]
    assert lease.retire()
    assert events == ["connect", "shutdown", "close", "retire"]
    with pytest.raises(ScopeDeniedError):
        lease.claim_viewer(lease.scope)
    assert lease.retire()


def test_failed_connect_is_not_replayed(monkeypatch):
    lease, _, events = lease_fixture(monkeypatch, fail=True)
    with pytest.raises(ConnectionRefusedError):
        lease.claim_viewer(lease.scope)
    with pytest.raises(ScopeDeniedError):
        lease.claim_viewer(lease.scope)
    assert events == ["connect", "close"]


def test_indeterminate_spawn_retains_cgroup_fence(monkeypatch):
    lease, _, events = lease_fixture(monkeypatch)
    lease._dispatch_attempted = True
    assert not lease.retire()
    assert not events and lease._fenced
