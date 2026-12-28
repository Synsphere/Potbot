"""Local startup regression tests: retry before dispatch, never after it."""

import errno
import os
import socket
import struct
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import connection_backoff as backoff
from potbot.tools import scoped_launcher as launcher
from potbot.tools import scoped_taskstats as taskstats
from potbot.tools import taskstats_exit as kernel
from potbot.tools import worker_telemetry


@pytest.fixture
def fake_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0, delays=[])
    monkeypatch.setattr(backoff.time, "monotonic", lambda: clock.now)

    def sleep(seconds):
        clock.delays.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(backoff.time, "sleep", sleep)
    monkeypatch.setattr(backoff.random, "uniform", lambda *_: 1.0)
    return clock


def test_backoff_recovers_transient_load_with_increasing_delay(fake_clock):
    calls = []

    def attempt(remaining):
        calls.append(remaining)
        if len(calls) < 4:
            raise BlockingIOError(errno.EAGAIN, "busy")
        return "ready"

    assert backoff.retry_before_dispatch(attempt, budget=3) == "ready"
    assert fake_clock.delays == [0.05, 0.1, 0.2]
    assert calls == sorted(calls, reverse=True)


def test_deadline_is_not_renewed(fake_clock):
    def attempt(remaining):
        assert remaining > 0
        raise TimeoutError

    with pytest.raises(TimeoutError):
        backoff.retry_before_dispatch(attempt, budget=0.12)
    assert fake_clock.now == pytest.approx(0.12)


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(errno.EACCES, "denied"),
        ValueError("invalid reply"),
        CapabilityUnavailableError("untrusted peer"),
    ],
)
def test_permanent_fault_never_retried(fake_clock, error):
    count = 0

    def attempt(_):
        nonlocal count
        count += 1
        raise error

    with pytest.raises(type(error)):
        backoff.retry_before_dispatch(attempt, budget=10)
    assert count == 1
    assert not fake_clock.delays


def test_launcher_reconnects_only_before_allocation(fake_clock, monkeypatch, tmp_path):
    endpoint = tmp_path / "broker.sock"
    created = []
    sent = []

    class Channel:
        def __init__(self):
            self.closed = False
            created.append(self)

        def settimeout(self, _):
            pass

        def connect(self, path):
            assert path == str(endpoint)
            if len(created) == 1:
                raise ConnectionRefusedError(errno.ECONNREFUSED, "busy")

        def close(self):
            self.closed = True

    monkeypatch.setattr(launcher, "check_endpoint", lambda _: None)
    monkeypatch.setattr(launcher.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(launcher.socket, "SOCK_SEQPACKET", 5, raising=False)
    monkeypatch.setattr(launcher.socket, "socket", lambda *_: Channel())
    monkeypatch.setattr(launcher, "_peer", lambda _: (1, 0, 0))
    monkeypatch.setattr(launcher, "_send", lambda *args: sent.append(args))

    def lost_reply(*_):
        raise TimeoutError

    monkeypatch.setattr(launcher, "_receive", lost_reply)
    with pytest.raises(CapabilityUnavailableError):
        launcher.ScopedWorkerLaunch(endpoint, uuid4())
    assert len(created) == 2
    assert all(c.closed for c in created)
    assert len(sent) == 1  # allocation dispatched once; indeterminate reply never replayed
    assert fake_clock.delays == [0.05]


def test_launcher_untrusted_peer_aborts_without_send(fake_clock, monkeypatch, tmp_path):
    class Channel:
        def settimeout(self, _):
            pass

        def connect(self, _):
            pass

        def close(self):
            pass

    monkeypatch.setattr(launcher, "check_endpoint", lambda _: None)
    monkeypatch.setattr(launcher.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(launcher.socket, "SOCK_SEQPACKET", 5, raising=False)
    monkeypatch.setattr(launcher.socket, "socket", lambda *_: Channel())
    monkeypatch.setattr(launcher, "_peer", lambda _: (1, 1000, 1000))
    monkeypatch.setattr(launcher, "_send", lambda *_: pytest.fail("untrusted send"))
    with pytest.raises(CapabilityUnavailableError, match="untrusted"):
        launcher.ScopedWorkerLaunch(tmp_path / "broker.sock", uuid4())
    assert not fake_clock.delays


def test_taskstats_retries_fresh_pre_dispatch_registration(fake_clock, monkeypatch):
    monkeypatch.setattr(kernel, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(kernel.socket, "AF_NETLINK", 16, raising=False)
    stream = kernel.TaskstatsExitStream()
    attempts = []

    def one(remaining):
        attempts.append(remaining)
        if len(attempts) < 3:
            raise CapabilityUnavailableError("initialization unavailable") from TimeoutError

    monkeypatch.setattr(stream, "_open_once", one)
    stream.open()
    assert len(attempts) == 3
    assert fake_clock.delays == [0.05, 0.1]


def test_taskstats_rejects_protocol_error_without_retry(fake_clock, monkeypatch):
    monkeypatch.setattr(kernel, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(kernel.socket, "AF_NETLINK", 16, raising=False)
    stream = kernel.TaskstatsExitStream()

    def one(_):
        raise CapabilityUnavailableError("malformed reply") from ValueError

    monkeypatch.setattr(stream, "_open_once", one)
    with pytest.raises(CapabilityUnavailableError):
        stream.open()
    assert not fake_clock.delays


def test_scoped_accounting_exchange_never_reconnects(monkeypatch):
    client = taskstats.ScopedTaskstatsClient.__new__(taskstats.ScopedTaskstatsClient)
    client._binding = {"worker_id": "test"}
    client._channel = SimpleNamespace(settimeout=lambda _: None)
    sent = []
    monkeypatch.setattr(taskstats, "_send", lambda *args: sent.append(args))

    def lost_reply(_):
        raise TimeoutError

    monkeypatch.setattr(taskstats, "_receive", lost_reply)
    with pytest.raises(CapabilityUnavailableError):
        client._exchange("coverage", pids=[10])
    assert len(sent) == 1


def test_original_prepare_fault_survives_finalization(monkeypatch):
    session = worker_telemetry.WorkerMonitorSession.__new__(worker_telemetry.WorkerMonitorSession)
    session._fault = None
    session._fault_phase = None
    session._fault_errno = None

    def failed(*_, **__):
        session._phase = "prepare_launcher_allocation"
        raise CapabilityUnavailableError("allocation failed") from TimeoutError(
            errno.ETIMEDOUT, "busy"
        )

    monkeypatch.setattr(session, "_prepare_command", failed)
    with pytest.raises(CapabilityUnavailableError):
        session.command(("fixture",))
    session._record_fault(CapabilityUnavailableError("no collector"), "sample_collector")
    assert session._fault_phase == "prepare_launcher_allocation"
    assert session._fault_errno == errno.ETIMEDOUT


def test_startup_budgets_cover_inner_handshake_without_unbounded_replay():
    assert launcher._LAUNCH_ALLOCATION_SECONDS > 8
    assert launcher._LAUNCH_PROXY_SECONDS > taskstats._OPEN_REPLY_SECONDS + 25
    assert taskstats._ACCOUNTING_REPLY_SECONDS > 6
    assert worker_telemetry._GUI_STARTUP_TIMEOUT > 8


def test_taskstats_failed_registration_closes_socket_before_new_attempt(fake_clock, monkeypatch):
    monkeypatch.setattr(kernel, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(kernel.socket, "AF_NETLINK", 16, raising=False)
    sockets = []

    class Channel:
        def __init__(self):
            self.closed = False
            sockets.append(self)

        def bind(self, _):
            pass

        def setsockopt(self, *_):
            pass

        def settimeout(self, _):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(kernel.socket, "socket", lambda *_: Channel())
    stream = kernel.TaskstatsExitStream()
    monkeypatch.setattr(kernel, "_online_cpus", lambda: "0")
    monkeypatch.setattr(stream, "_send", lambda *_, **__: 1)
    payload = kernel._GENL.pack(1, 1, 0) + kernel._pack_attr(1, struct.pack("=H", 92))
    family_reply = (
        kernel._NLMSG.pack(kernel._NLMSG.size + len(payload), kernel._GENL_ID_CTRL, 0, 1, 0)
        + payload
    )
    replies = []

    def reply(_sequence, _deadline):
        replies.append(len(sockets))
        if len(sockets) == 1:
            raise TimeoutError
        return family_reply if len(replies) == 2 else b""

    monkeypatch.setattr(stream, "_recv_init", reply)
    monkeypatch.setattr(
        kernel.threading,
        "Thread",
        lambda **_: SimpleNamespace(start=lambda: None, is_alive=lambda: True),
    )
    stream.open()
    assert len(sockets) == 2
    assert sockets[0].closed and not sockets[1].closed
    assert stream.healthy
    assert replies == [1, 2, 2]
    assert fake_clock.delays == [0.05]


@pytest.mark.skipif(os.name != "posix", reason="real Unix SOCK_SEQPACKET transport")
def test_real_delayed_socket_activation_recovers_without_replay(monkeypatch, tmp_path):
    endpoint = tmp_path / "fixture.sock"
    received = []
    monkeypatch.setattr(launcher, "check_endpoint", lambda _: None)
    # The unprivileged fixture only substitutes root ownership verification;
    # the connect, retry, accept and message are real Unix socket operations.
    monkeypatch.setattr(launcher, "_peer", lambda _: (1, 0, 0))

    def activate():
        time.sleep(0.18)
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
            server.bind(str(endpoint))
            server.listen(1)
            server.settimeout(5)
            peer, _ = server.accept()
            with peer:
                peer.settimeout(3)
                received.append(peer.recv(128))

    server = threading.Thread(target=activate, daemon=True)
    server.start()
    with launcher._connect_launcher(endpoint) as client:
        client.send(b"one-test-allocation")
    server.join(timeout=6)
    assert not server.is_alive()
    assert received == [b"one-test-allocation"]
