"""T02.3 contract tests. Real child processes require the Linux sandbox."""

from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.interactive_supervisor import InteractiveProcessSupervisor
from potbot.tools.supervisor import ProcessRequest
from tests.fixtures.isolated_process import simulated_launch


class RejectBackend:
    def prepare(self, **_):
        raise CapabilityUnavailableError("No sandbox qualified")


def request(tmp_path: Path, script: Path, *, timeout: int = 1500) -> ProcessRequest:
    root = tmp_path / "workspace"
    root.mkdir(exist_ok=True)
    return ProcessRequest(
        argv=(sys.executable, "-u", str(script)),
        cwd=root,
        workspace_root=root,
        sandbox_root=tmp_path,
        read_only_roots=(script,),
        timeout_ms=timeout,
        max_output_bytes=4096,
    )


def run(coro):
    return asyncio.run(coro)


def script(tmp_path: Path, code: str) -> Path:
    path = tmp_path / "child.py"
    path.write_text(code, encoding="utf-8")
    return path


def test_missing_isolation_fails_closed_before_spawn(tmp_path: Path):
    source = script(tmp_path, 'print("should never execute")')

    async def scenario():
        with pytest.raises(CapabilityUnavailableError):
            await InteractiveProcessSupervisor(RejectBackend()).open(request(tmp_path, source))

    run(scenario())


def test_bidirectional_pipes_and_no_parent_environment(tmp_path: Path, monkeypatch):
    source = script(
        tmp_path,
        'import os,sys\nfor line in sys.stdin:\n print(line.strip()+"/"+str(os.getenv("POTBOT_SECRET_CANARY")),flush=True)\n',
    )
    monkeypatch.setenv("POTBOT_SECRET_CANARY", "must-not-inherit")

    async def scenario():
        async with await InteractiveProcessSupervisor().open(request(tmp_path, source)) as proc:
            proc.writer.write(b"ping\n")
            await proc.writer.drain()
            assert await asyncio.wait_for(proc.reader.readline(), 1) == b"ping/None\n"
            assert proc.remaining_seconds() > 0
        assert proc.process.returncode == 0
        assert proc.closed

    run(scenario())


def test_stderr_flood_is_drained_not_returned(tmp_path: Path):
    source = script(
        tmp_path,
        'import sys\nsys.stderr.write("X"*200000)\nsys.stderr.flush()\nprint("done",flush=True)\n',
    )

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(request(tmp_path, source))
        assert await asyncio.wait_for(proc.reader.readline(), 2) == b"done\n"
        report = await proc.close()
        assert report.stderr_bytes == 200000
        assert report.stderr_truncated
        assert not hasattr(report, "stderr")
        assert report.processes_stopped

    run(scenario())


def test_watchdog_terminates_idle_child_and_reaps(tmp_path: Path):
    source = script(tmp_path, "import time\ntime.sleep(30)\n")

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(request(tmp_path, source, timeout=100))
        await asyncio.wait_for(proc.process.wait(), 3)
        assert proc.closed
        assert proc.process.returncode is not None

    run(scenario())


@pytest.mark.parametrize("ignore_launcher_term", [False, True])
def test_cancellation_during_shutdown_waits_for_reap_before_propagating(
    tmp_path: Path, monkeypatch, ignore_launcher_term: bool
):
    source = script(
        tmp_path,
        "import signal,time\nsignal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        'print("ready",flush=True)\ntime.sleep(30)\n',
    )

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(request(tmp_path, source, timeout=10_000))
        assert await asyncio.wait_for(proc.reader.readline(), 2) == b"ready\n"
        # The guest ignores SIGTERM, but Bubblewrap itself can exit on it.
        # Suppress only the graceful signal in the escalation case. The real
        # process group must still be killed and reaped before timeout returns.
        if ignore_launcher_term:
            send = proc._signal

            def ignore_term(*, force: bool) -> None:
                if force:
                    send(force=True)

            monkeypatch.setattr(proc, "_signal", ignore_term)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(proc.close(), timeout=0.02)
        assert proc.process.returncode is not None
        receipt = await proc.close(force=True)
        assert receipt.processes_stopped
        assert receipt.forced_termination is ignore_launcher_term
        assert receipt.return_code == -(signal.SIGKILL if ignore_launcher_term else signal.SIGTERM)

    run(scenario())


def test_closes_after_early_child_exit(tmp_path: Path):
    source = script(tmp_path, "raise SystemExit(13)\n")

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(request(tmp_path, source))
        await proc.process.wait()
        report = await proc.close()
        assert report.return_code == 13
        assert report.processes_stopped

    run(scenario())


def test_authoritative_cancellation_stops_process(tmp_path: Path):
    source = script(tmp_path, "import time\ntime.sleep(30)\n")
    cancelled = [False]

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(
            request(tmp_path, source, timeout=5000), cancelled=lambda: cancelled[0]
        )
        cancelled[0] = True
        await asyncio.wait_for(proc.process.wait(), 3.0)
        assert proc.closed
        assert proc.process.returncode is not None

    run(scenario())


def test_cancel_check_failure_fails_closed(tmp_path: Path):
    source = script(tmp_path, "import time\ntime.sleep(30)\n")

    def broken():
        raise RuntimeError("database lease unavailable")

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(
            request(tmp_path, source, timeout=5000), cancelled=broken
        )
        await asyncio.wait_for(proc.process.wait(), 3.0)
        assert proc.closed
        assert proc.process.returncode is not None

    run(scenario())


def test_forced_shutdown_terminates_subprocess_group(tmp_path: Path):
    source = script(
        tmp_path,
        "import subprocess,sys,time\n"
        'child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"])\n'
        "print(child.pid,flush=True)\n"
        "time.sleep(120)\n",
    )

    async def scenario():
        proc = await InteractiveProcessSupervisor().open(request(tmp_path, source, timeout=3000))
        assert int((await asyncio.wait_for(proc.reader.readline(), 2)).decode()) > 0

        # Child PIDs in the guest do not identify host processes. Observe
        # descendants of this one launcher while the child is still running.
        def descendants(pid):
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
            return children + [child for p in children for child in descendants(p)]

        observed = descendants(proc.process.pid)
        assert observed
        report = await proc.close(force=True)
        assert report.forced_termination
        assert report.processes_stopped
        # A killed grandchild can briefly be a zombie under PID 1 in CI;
        # either disappearance or zombie state shows it no longer executes.
        for _ in range(30):
            states = []
            for child_pid in observed:
                try:
                    states.append(Path(f"/proc/{child_pid}/status").read_text())
                except (FileNotFoundError, ProcessLookupError):
                    continue
            if all("State:\tZ" in state for state in states):
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail("grandchild remains runnable after process group shutdown")

    run(scenario())


def test_monitored_launch_uses_native_wrapper_without_python_preexec(tmp_path, monkeypatch):
    from dataclasses import replace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from potbot.tools import interactive_supervisor as module
    from potbot.tools.shared_workspace_isolation import SharedWorkspaceBubblewrapBackend

    source = script(tmp_path, "raise AssertionError('must never execute')")
    selected = replace(
        request(tmp_path, source),
        telemetry_workspace_id=uuid4(),
        telemetry_agent_id=uuid4(),
        telemetry_run_id=uuid4(),
    )

    class FixtureBackend(SharedWorkspaceBubblewrapBackend):
        def __init__(self):
            self.runtime = SimpleNamespace(home=selected.workspace_root)

        def prepare(self, *, argv, status_fd, **kwargs):
            return simulated_launch(argv, status_fd)

    class FixtureMonitor:
        launch_fds = ()

        def __init__(self, *args, **kwargs):
            pass

        def command(self, argv, *, pass_fds):
            return ("/operator/cgroup-join", "/operator/cgroup", "--", *argv)

        def finish(self, *, confirmed_stopped):
            assert confirmed_stopped
            return False

    config = SimpleNamespace(
        audit_root=tmp_path / "audit",
        strace=tmp_path / "strace",
        cgroup_root=tmp_path / "cgroup",
        scoped_launcher=None,
    )
    spawn = AsyncMock(side_effect=RuntimeError("fixture stops before spawning"))
    monkeypatch.setattr(module, "WorkerMonitorSession", FixtureMonitor)
    monkeypatch.setattr(module.asyncio.BaseEventLoop, "subprocess_exec", spawn)
    with pytest.raises(RuntimeError, match="fixture stops before spawning"):
        run(InteractiveProcessSupervisor(FixtureBackend(), monitor_config=config).open(selected))
    assert spawn.await_count == 1
    assert spawn.await_args.args[1:4] == ("/operator/cgroup-join", "/operator/cgroup", "--")
    assert spawn.await_args.args[4] == "/usr/bin/prlimit"
    assert spawn.await_args.args[-len(selected.argv) :] == selected.argv
    assert "preexec_fn" not in spawn.await_args.kwargs
