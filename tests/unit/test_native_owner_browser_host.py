"""Host-side one-shot owner authorization transport (synthetic pipes)."""

from __future__ import annotations

import json
import socketserver
import threading
import time
from uuid import uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.connect_policy import ConnectPolicy
from potbot.tools.native_owner_browser import NativeOwnerGrant
from potbot.tools.native_owner_browser_worker import parse_owner_launch

if not hasattr(socketserver, "UnixStreamServer"):
    pytest.skip("Native owner host gateway is Linux/Unix only", allow_module_level=True)

from potbot.tools import native_owner_browser_host as host  # noqa: E402

TOKEN = "synthetic_" + "a" * 36


def gateway_fixture(monkeypatch):
    grant = NativeOwnerGrant(
        uuid4(), "fixture.example", ("fixture.example", "idp.example"), time.time() + 60
    )
    gateway = object.__new__(host.NativeOwnerConnectGateway)
    gateway.grant = grant
    gateway.policy = ConnectPolicy(grant.hosts)
    gateway.token = TOKEN
    gateway.deadline = time.monotonic() + 60
    gateway._launch_lock = threading.Lock()
    gateway._closed = False
    gateway._issued = False
    gateway._server = object()
    monkeypatch.setattr(host, "network_namespace_identity", lambda: (12, 34))
    return gateway


def test_owner_envelope_one_shot_and_exact(monkeypatch):
    gw = gateway_fixture(monkeypatch)
    with pytest.raises(ValueError):
        gw.issue_launch("https://idp.example/")
    raw = gw.issue_launch("https://fixture.example/signin/")
    launch = parse_owner_launch(raw)
    assert launch.grant == gw.grant and launch.gateway_token == TOKEN
    assert launch.host_identity == (12, 34)
    with pytest.raises(ScopeDeniedError):
        gw.issue_launch("https://fixture.example/signin/")


def test_old_or_broadened_gateway_cannot_issue(monkeypatch):
    gw = gateway_fixture(monkeypatch)
    gw.policy = ConnectPolicy(("fixture.example", "idp.example", "other.example"))
    with pytest.raises(ScopeDeniedError):
        gw.issue_launch("https://fixture.example/signin/")


class Pipe:
    def __init__(self):
        self.closed = False
        self.data = b""

    def write(self, value):
        self.data += value
        return len(value)

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def fileno(self):
        return 12


class Process:
    def __init__(self):
        self.stdin, self.stdout = Pipe(), Pipe()
        self.terminated = False

    def poll(self):
        return -15 if self.terminated else None

    def terminate(self):
        self.terminated = True


def test_owner_start_once_and_close_command_pipe(monkeypatch):
    gw = gateway_fixture(monkeypatch)
    process = Process()
    monkeypatch.setattr(host.select, "select", lambda *_args: ([12], [], []))
    monkeypatch.setattr(host.os, "read", lambda *_args: host._READY)
    channel = host.NativeOwnerLaunchChannel(process, gw)
    receipt = channel.start("https://fixture.example/signin/")
    assert receipt == {"phase": "native_browser_process_started"}
    assert TOKEN not in repr(receipt)
    assert process.stdin.closed
    assert json.loads(process.stdin.data)["ownerOnly"] is True
    assert not process.terminated
    with pytest.raises(StateMismatchError):
        channel.start("https://fixture.example/signin/")


def test_uncertain_startup_revokes_without_replay(monkeypatch):
    gw = gateway_fixture(monkeypatch)
    process = Process()
    closed = []
    monkeypatch.setattr(gw, "close", lambda: closed.append(True))
    monkeypatch.setattr(host.select, "select", lambda *_args: ([12], [], []))
    monkeypatch.setattr(
        host.os, "read", lambda *_args: b'{"phase":"unexpected","private":"secret"}\n'
    )
    channel = host.NativeOwnerLaunchChannel(process, gw)
    with pytest.raises(StateMismatchError, match="failed or uncertain"):
        channel.start("https://fixture.example/signin/")
    assert closed == [True] and process.stdin.closed and process.terminated
    with pytest.raises(StateMismatchError):
        channel.start("https://fixture.example/signin/")
