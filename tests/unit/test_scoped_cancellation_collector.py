"""Use real EOF/readiness to keep cancellation separate from lost accounting."""

from __future__ import annotations

import json
import os
import socket
import subprocess
from contextlib import ExitStack
from pathlib import Path

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import scoped_launcher as launcher

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Unix descriptor readiness")


def _descriptor(stack: ExitStack, *, ready: bool = False) -> int:
    reader, writer = os.pipe()
    stack.callback(os.close, reader)
    stack.callback(os.close, writer)
    if ready:
        os.write(writer, b"ready")
    return reader


def _run(tmp_path: Path, monkeypatch, *, event: str, reply_lost: bool = False, audit_exit=0):
    calls = []
    with ExitStack() as stack:
        channel, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        stack.enter_context(channel)
        stack.enter_context(peer)
        cgroup = tmp_path / "cgroup"
        cgroup.mkdir()
        (cgroup / "cgroup.kill").write_bytes(b"")
        cgroup_fd = os.open(cgroup, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, cgroup_fd)
        worker_exit = _descriptor(stack, ready=event == "worker")
        auditor_exit = _descriptor(stack, ready=event == "auditor")
        if event == "disconnect":
            peer.shutdown(socket.SHUT_RDWR)
        if reply_lost:

            def failed_reply(*_args):
                raise BrokenPipeError("proxy closed after worker readiness")

            monkeypatch.setattr(launcher, "_send", failed_reply)

        class Worker:
            returncode = None

            def wait(self, timeout=None):
                calls.append(("worker-stopped", timeout))
                self.returncode = -9 if (cgroup / "cgroup.kill").read_bytes() else 0
                return self.returncode

        class Auditor:
            def wait(self, timeout=None):
                assert calls and calls[-1][0] == "worker-stopped"
                if event == "disconnect" or reply_lost:
                    assert (cgroup / "cgroup.kill").read_bytes() == b"1\n"
                # This is the opportunity the old disconnect path removed:
                # collect all exit records before accepting controller close.
                calls.append(("coverage-then-close", timeout))
                if isinstance(audit_exit, Exception):
                    raise audit_exit
                return audit_exit

        def stop_tracees(_cgroup_fd, worker):
            # Tracee-stop mechanics have their own pidfd regression tests.
            (cgroup / "cgroup.kill").write_bytes(b"1\n")
            worker.wait(timeout=5)

        monkeypatch.setattr(launcher, "_stop_scoped_tracees", stop_tracees)
        worker, auditor = Worker(), Auditor()
        launcher._finish_scoped_worker(
            channel, worker, auditor, cgroup_fd, worker_exit, auditor_exit
        )
        response = None if event == "disconnect" or reply_lost else json.loads(peer.recv(1024))
    return calls, response


def test_proxy_eof_retains_collector_until_kernel_coverage(tmp_path, monkeypatch):
    calls, response = _run(tmp_path, monkeypatch, event="disconnect")
    assert calls == [("worker-stopped", 5), ("coverage-then-close", 120)]
    assert response is None


def test_lost_exit_reply_still_retains_collector(tmp_path, monkeypatch):
    calls, response = _run(tmp_path, monkeypatch, event="worker", reply_lost=True)
    assert calls == [("worker-stopped", None), ("worker-stopped", 5), ("coverage-then-close", 120)]
    assert response is None


def test_normal_worker_exit_keeps_exact_exit_reply(tmp_path, monkeypatch):
    calls, response = _run(tmp_path, monkeypatch, event="worker")
    assert calls == [("worker-stopped", None), ("coverage-then-close", 120)]
    assert response == {"exit": 0}


def test_collector_loss_is_not_accepted_as_guest_completion(tmp_path, monkeypatch):
    with pytest.raises(CapabilityUnavailableError, match="lost its collector"):
        _run(tmp_path, monkeypatch, event="auditor")


@pytest.mark.parametrize("audit_exit", [125, subprocess.TimeoutExpired("collector", 120)])
def test_collector_failure_or_timeout_remains_a_failure(tmp_path, monkeypatch, audit_exit):
    with pytest.raises((CapabilityUnavailableError, subprocess.TimeoutExpired)):
        _run(tmp_path, monkeypatch, event="disconnect", audit_exit=audit_exit)


def test_late_accounting_has_bounded_post_exit_budget(tmp_path, monkeypatch):
    calls, response = _run(tmp_path, monkeypatch, event="worker")
    assert calls[0] == ("worker-stopped", None)
    assert calls[1][0] == "coverage-then-close"
    # Observed Dragon WSL tracee exit was over 43s before receipt failure.
    # The guest is already stopped; only the auditor is given time to close.
    assert 45 < calls[1][1] <= 120
    assert response == {"exit": 0}
