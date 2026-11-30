"""Cancellation preserves the tracer while stopping only bound guest pidfds."""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import scoped_launcher as launcher
from potbot.tools import worker_telemetry as telemetry

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix descriptor accounting")


def test_stop_tracees_excludes_tracer_and_closes_owned_pidfds(tmp_path, monkeypatch):
    (tmp_path / "cgroup.procs").write_bytes(b"100\n201\n202\n")
    signalled = []
    opened = {}

    class Tracer:
        pid = 100

        def poll(self):
            return 0 if signalled == [201, 202] else None

        def wait(self, timeout):
            assert timeout == 5 and self.poll() == 0
            return 0

    def pidfd(pid):
        assert pid in {201, 202}
        fd = os.open(os.devnull, os.O_RDONLY)
        opened[fd] = pid
        return fd

    def send(fd, sig):
        assert sig == signal.SIGKILL
        signalled.append(opened[fd])

    monkeypatch.setattr(launcher.os, "pidfd_open", pidfd)
    monkeypatch.setattr(launcher.signal, "pidfd_send_signal", send)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        launcher._stop_scoped_tracees(fd, Tracer())
    finally:
        os.close(fd)
    assert signalled == [201, 202]
    for descriptor in opened:
        with pytest.raises(OSError):
            os.fstat(descriptor)


@pytest.mark.parametrize("members", [b"1\n201\n", b"not-a-pid\n", b"0\n"])
def test_invalid_bound_membership_fails_before_signalling(tmp_path, monkeypatch, members):
    (tmp_path / "cgroup.procs").write_bytes(members)
    tracer = type("Tracer", (), {"pid": 100, "poll": lambda self: None})()
    monkeypatch.setattr(launcher.os, "pidfd_open", lambda _pid: pytest.fail("invalid member"))
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(CapabilityUnavailableError, match="membership"):
            launcher._stop_scoped_tracees(fd, tracer)
    finally:
        os.close(fd)


def test_monitor_waits_for_scoped_tracer_exit_before_whole_group_fallback(monkeypatch):
    populations = iter([True, True, False])
    slept = []
    monkeypatch.setattr(telemetry, "_cgroup_populated", lambda _path: next(populations))
    monkeypatch.setattr(telemetry.time, "sleep", slept.append)
    collector = type("Collector", (), {"healthy": True})()
    telemetry._wait_for_scoped_trace_shutdown(Path("/bound/group"), collector)
    assert slept == [0.01, 0.01]


def test_monitor_does_not_wait_on_a_lost_collector(monkeypatch):
    monkeypatch.setattr(telemetry, "_cgroup_populated", lambda _path: True)
    monkeypatch.setattr(telemetry.time, "sleep", lambda _seconds: pytest.fail("lost collector"))
    collector = type("Collector", (), {"healthy": False})()
    telemetry._wait_for_scoped_trace_shutdown(Path("/bound/group"), collector)
