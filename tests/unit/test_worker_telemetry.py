"""Operator telemetry: parser, host accounting and privacy/fail-closed contracts."""

from __future__ import annotations

import io
import json
from collections import Counter
from pathlib import Path

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.worker_telemetry import (
    OperatorTelemetryReader,
    _cgroup_usage,
    _composite_load,
    _private_root,
    _safe_read,
    _safe_write,
    _trace_events,
    _UtilisationWindow,
)


def test_trace_parser_records_pid_and_access_mode_without_disclosing_buffers(tmp_path: Path):
    trace = tmp_path / "trace.12345"
    trace.write_text(
        """1792130000.123456 openat(AT_FDCWD, "/home/agent/input.txt", O_RDONLY|O_CLOEXEC) = 3</home/agent/input.txt> <0.00001>\n1792130000.123457 read(3</home/agent/input.txt>, "SECRET", 6) = 6 <0.00001>\n1792130000.123458 openat(AT_FDCWD, "/home/agent/out.bin", O_RDWR|O_CREAT, 0600) = 4</home/agent/out.bin> <0.00001>\n1792130000.123459 write(4</home/agent/out.bin>, "SECRET", 6) = 6 <0.00001>\n1792130000.123460 execve("/usr/bin/python3", ["python3"], 0x7ffd) = 0 <0.0001>\n"""
    )
    output, counts = io.StringIO(), Counter()
    n = _trace_events(trace, 12345, output, counts)
    rows = [json.loads(x) for x in output.getvalue().splitlines()]
    assert n == 5
    assert counts["openat"] == 2 and counts["write"] == 1
    assert {(r["path"], r["mode"]) for r in rows} >= {
        ("/home/agent/input.txt", "read"),
        ("/home/agent/out.bin", "read_write"),
        ("/home/agent/out.bin", "write"),
        ("/usr/bin/python3", "execute"),
    }
    assert (
        "SECRET" not in output.getvalue()
    )  # only raw operator-only trace contains syscall buffers
    assert {row["pid"] for row in rows} == {12345}


def test_failed_syscall_is_reported_not_claimed_as_access(tmp_path: Path):
    trace = tmp_path / "trace.11"
    trace.write_text(
        '1792130000.123456 openat(AT_FDCWD, "/missing", O_RDONLY) = -1 ENOENT <0.0001>\n'
    )
    output = io.StringIO()
    assert _trace_events(trace, 11, output, Counter()) == 1
    assert json.loads(output.getvalue())["result_error"] is True


def test_strict_private_writes_and_no_follow(tmp_path: Path):
    root = tmp_path / "audit"
    root.mkdir(mode=0o700)
    assert _private_root(root) == root
    head = root / "live.json"
    _safe_write(head, {"schema": 1, "state": "running"})
    assert _safe_read(head)["schema"] == 1
    assert head.stat().st_mode & 0o077 == 0
    head.unlink()
    head.symlink_to(tmp_path / "victim")
    with pytest.raises(OSError):
        _safe_read(head)
    with pytest.raises(ScopeDeniedError):
        _safe_write(head, {})
    root.chmod(0o777)
    with pytest.raises(ScopeDeniedError):
        _private_root(root)


def test_kernel_cgroup_lifetime_counter_parser(tmp_path: Path):
    (tmp_path / "cpu.stat").write_text("usage_usec 101\nuser_usec 70\nsystem_usec 31\n")
    (tmp_path / "io.stat").write_text(
        "8:0 rbytes=12 wbytes=9 rios=1 wios=1\n8:1 rbytes=8 wbytes=4\n"
    )
    (tmp_path / "memory.current").write_text("450\n")
    (tmp_path / "memory.peak").write_text("800\n")
    (tmp_path / "pids.current").write_text("0\n")
    assert _cgroup_usage(tmp_path) == {
        "cpu_usec": 101,
        "user_usec": 70,
        "system_usec": 31,
        "read_bytes": 20,
        "write_bytes": 13,
        "memory_current_bytes": 450,
        "memory_peak_bytes": 800,
        "pids_current": 0,
    }


def test_three_minute_and_spike_weighting():
    win = _UtilisationWindow()
    win.put(0, 0.2)
    win.put(100, 0.2)
    win.put(101, 1.0)
    assert win.average(2) > win.average(180)
    for t in range(102, 400):
        win.put(t, 1.0)
    assert 0.99 < win.average(180) <= 1


def test_global_reader_never_exposes_private_paths_or_foreign_agents(tmp_path: Path):
    import uuid

    workspace = uuid.uuid4()
    other = uuid.uuid4()
    root = tmp_path / "audit"
    root.mkdir(mode=0o700)
    for w in (workspace, other):
        worker_dir = root / str(w) / str(uuid.uuid4())
        worker_dir.mkdir(parents=True, mode=0o700)
        _safe_write(
            worker_dir / "live.json",
            {
                "schema": 1,
                "state": "running",
                "workspace_id": str(w),
                "agent_id": str(uuid.uuid4()),
                "worker_id": str(uuid.uuid4()),
                "identity_kind": "agent",
                "sampled_at": __import__("time").time(),
                "usage": {"cpu_usec": 10, "pids_current": 1, "memory_current_bytes": 100},
            },
        )
    reader = OperatorTelemetryReader(root)
    report = reader.snapshot(workspace)
    assert report["schema"] == 1
    assert len(report["workers"]) == 1 and len(report["agents"]) == 1
    assert str(other) not in json.dumps(report)
    assert "/proc/" not in json.dumps(report)
    assert set(report["system"]) >= {"load3m", "load2s", "pressure", "memoryUsed"}


def test_system_pressure_contributes_to_total_load_not_just_cpu():
    assert _composite_load(0.12, {"cpu": {"avg10": 12.0}, "io": {"avg10": 85.0}}) == 0.85
    assert _composite_load(0.91, {"cpu": {"avg10": 40.0}, "memory": {"avg10": 50.0}}) == 0.91
    assert _composite_load(0, {}) == 0


def test_trace_parser_reassembles_interrupted_syscalls_and_dual_path_ops(tmp_path: Path):
    trace = tmp_path / "trace.998"
    trace.write_text("""1792130000.100000 openat(AT_FDCWD, "/home/agent/wait.log", O_RDWR|O_CREAT, 0640 <unfinished ...>
1792130000.100123 <... openat resumed>) = 3</home/agent/wait.log> <0.000123>
1792130000.200000 renameat2(AT_FDCWD, "/home/old", AT_FDCWD, "/home/new", 0) = 0 <0.000045>
1792130000.250000 mmap(NULL, 4096, PROT_READ, MAP_PRIVATE, 3</home/agent/wait.log>, 0) = 0x42 <0.000080>
""")
    output, counts, integrity, timing = io.StringIO(), Counter(), {}, {}
    n = _trace_events(trace, 998, output, counts, integrity=integrity, timing=timing)
    rows = [json.loads(v) for v in output.getvalue().splitlines()]
    assert n == 4
    assert counts == {"openat": 1, "renameat2": 1, "mmap": 1}
    assert integrity == {"unpaired_syscalls": 0}
    assert timing == {"syscall_wall_usec": 248}
    assert rows[0]["path"] == "/home/agent/wait.log"
    assert rows[0]["mode"] == "read_write" and rows[0]["time"] == 1792130000.1
    assert {(row.get("path_role"), row["path"]) for row in rows[1:3]} == {
        ("source", "/home/old"),
        ("destination", "/home/new"),
    }
    assert rows[3]["mode"] == "read"


def test_trace_missing_continuation_cannot_be_marked_complete(tmp_path: Path):
    trace = tmp_path / "trace.4"
    trace.write_text("""1792130000.100000 openat(AT_FDCWD, "/home/a", O_RDWR <unfinished ...>
1792130000.200000 openat(AT_FDCWD, "/home/b", O_RDONLY) = 3 <0.0001>
1792130000.300000 <... write resumed>) = 8 <0.0001>
""")
    output, integrity = io.StringIO(), {}
    assert _trace_events(trace, 4, output, Counter(), integrity=integrity) == 1
    assert integrity["unpaired_syscalls"] == 2


def test_native_cgroup_launcher_joins_before_exec_and_rejects_symlinks(tmp_path: Path):
    """No real cgroup privilege needed: kernel cgroup.procs semantics tested separately."""
    import hashlib
    import shutil
    import subprocess

    from potbot.tools.worker_telemetry import WorkerMonitorConfig

    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("C compiler not installed")
    helper_source = Path(__file__).resolve().parents[2] / "native/potbot-cgroup-join/cgroup_join.c"
    if not helper_source.is_file():
        pytest.skip("native launcher source unavailable in partial test fixture")
    helper = tmp_path / "join"
    subprocess.run(
        [compiler, "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(helper), str(helper_source)],
        check=True,
    )
    leaf = tmp_path / "leaf"
    leaf.mkdir()
    procs = leaf / "cgroup.procs"
    procs.write_text("")
    process = subprocess.run(
        [str(helper), str(leaf), "--", "/bin/sh", "-c", "printf joined"],
        capture_output=True,
        text=True,
    )
    assert process.returncode == 0 and process.stdout == "joined"
    assert procs.read_text() == "0\n"
    procs.unlink()
    procs.symlink_to(tmp_path / "outside")
    process = subprocess.run(
        [str(helper), str(leaf), "--", "/bin/sh", "-c", "exit 0"], capture_output=True, text=True
    )
    assert process.returncode != 0
    assert not (tmp_path / "outside").exists()
    assert subprocess.run([str(helper), str(leaf), "--", "sh"], capture_output=True).returncode != 0
    # Host-side config is fail-closed on unpinned helper or tracer bytes.
    audit = tmp_path / "audit"
    audit.mkdir(mode=0o700)
    (leaf / "cgroup.controllers").write_text("cpu io memory pids")
    (tmp_path / "tracer").write_text("#!/bin/sh\nexit 0\n")
    tracer = tmp_path / "tracer"
    tracer.chmod(0o755)

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    config = WorkerMonitorConfig(audit, leaf, tracer, helper, digest(tracer), digest(helper))
    assert config.cgroup_join == helper
    saved_digest = digest(tracer)
    tracer.write_text("#!/bin/sh\nexit 1\n")
    with pytest.raises(Exception, match="pin|differs"):
        WorkerMonitorConfig(audit, leaf, tracer, helper, saved_digest, digest(helper))


def test_symlink_target_is_not_reported_as_file_access(tmp_path: Path):
    trace = tmp_path / "trace.1"
    trace.write_text(
        '1792130000.123 symlinkat("../not-opened-target", AT_FDCWD, "/home/created-link") = 0 <0.001>\n'
    )
    output = io.StringIO()
    assert _trace_events(trace, 1, output, Counter()) == 1
    row = json.loads(output.getvalue())
    assert row["path"] == "/home/created-link" and row["path_role"] == "destination"


def test_cgroup_cleanup_is_idempotent_and_fail_closed(tmp_path: Path):
    from potbot.tools.worker_telemetry import _terminate_cgroup

    (tmp_path / "cgroup.procs").write_text("")
    events = tmp_path / "cgroup.events"
    events.write_text("populated 0\nfrozen 0\n")
    assert _terminate_cgroup(tmp_path, attempts=1, interval=0)
    # An empty direct member list can still have live descendant cgroups.
    events.write_text("populated 1\nfrozen 0\n")
    (tmp_path / "cgroup.kill").write_text("")
    assert not _terminate_cgroup(tmp_path, attempts=2, interval=0)
    assert (tmp_path / "cgroup.kill").read_text() == "1\n"
    (tmp_path / "cgroup.kill").unlink()
    (tmp_path / "cgroup.kill").symlink_to(tmp_path / "untrusted")
    import pytest

    with pytest.raises(OSError):
        _terminate_cgroup(tmp_path, attempts=1, interval=0)
    assert not (tmp_path / "untrusted").exists()


@pytest.mark.parametrize("released,terminal", [(True, True), (False, True), (True, False)])
def test_final_audit_receipt_requires_cgroup_release_and_trace_end(
    tmp_path: Path, monkeypatch, released: bool, terminal: bool
):
    from types import SimpleNamespace
    from uuid import uuid4

    from potbot.tools import worker_telemetry as module

    audit, cgroup_root = tmp_path / "audit", tmp_path / "cgroups"
    audit.mkdir(mode=0o700)
    cgroup_root.mkdir()
    monkeypatch.setattr(module, "_cgroup_usage", lambda _: {})
    monkeypatch.setattr(module.WorkerMonitorSession, "_sample", lambda _: None)
    monitor = module.WorkerMonitorSession(
        SimpleNamespace(
            audit_root=audit,
            cgroup_root=cgroup_root,
            max_trace_bytes=1 << 20,
            scoped_taskstats=None,
            monitor_shutdown_seconds=10.0,
        ),
        uuid4(),
        uuid4(),
        "a" * 64,
    )
    events = monitor.cgroup / "cgroup.events"
    events.write_text("populated 0\n")
    if released:
        rmdir = Path.rmdir

        def remove_cgroup(path: Path) -> None:
            if path == monitor.cgroup:
                events.unlink()
            rmdir(path)

        monkeypatch.setattr(Path, "rmdir", remove_cgroup)
    monitor._kernel = SimpleNamespace(
        coverage=lambda pids: {
            pid: SimpleNamespace(pid=pid, public_private_record=lambda: {}) for pid in pids
        },
        close=lambda: None,
    )
    teardown = []
    monitor._thread = SimpleNamespace(
        join=lambda *, timeout: teardown.append(("sampler", timeout, monitor._stop.is_set())),
        is_alive=lambda: False,
    )
    monitor._scoped_launch = SimpleNamespace(close=lambda: teardown.append(("launcher",)))
    monkeypatch.setattr(
        module, "_wait_for_scoped_trace_shutdown", lambda *_: teardown.append(("trace",))
    )
    trace = "1793000000.0001 getpid() = 121 <0.0001>\n"
    if terminal:
        trace += "1793000000.0002 +++ exited with 0 +++\n"
    trace_path = monitor.path / "trace.121"
    trace_path.write_text(trace)
    trace_path.chmod(0o644)
    assert monitor.finish(confirmed_stopped=True) is (released and terminal)
    assert teardown == [("sampler", 10.0, True), ("launcher",), ("trace",)]
    assert trace_path.stat().st_mode & 0o777 == 0o600
    receipt = json.loads((monitor.path / "lifetime.json").read_text())
    assert receipt["audit_complete"] is (released and terminal)
    assert receipt["process_tree"]["missing_exit_count"] == (0 if terminal else 1)
    if not released:
        assert receipt["audit_failure"] == "cgroup_release_unconfirmed"
        assert monitor.cgroup.exists()


def test_completed_trace_hardlink_cannot_change_another_file_mode(tmp_path: Path) -> None:
    from potbot.tools.worker_telemetry import _seal_worker_trace

    other = tmp_path / "other"
    other.write_text("protected file")
    other.chmod(0o644)
    trace = tmp_path / "trace.99"
    trace.hardlink_to(other)
    with pytest.raises(ScopeDeniedError, match="unsafe custody"):
        _seal_worker_trace(trace)
    assert other.stat().st_mode & 0o777 == 0o644


@pytest.mark.skipif(not hasattr(__import__("os"), "pidfd_open"), reason="Linux pidfd evidence")
class TestGuiChildAdmission:
    def fixture(self, tmp_path):
        import threading
        from types import SimpleNamespace

        from potbot.tools.worker_telemetry import WorkerMonitorSession

        session = object.__new__(WorkerMonitorSession)
        session.path = tmp_path / "audit"
        session.path.mkdir(mode=0o700)
        session.cgroup = tmp_path / "leaf"
        session.cgroup.mkdir()
        (session.cgroup / "cgroup.events").write_text("populated 0\n")
        session.config = SimpleNamespace(max_trace_bytes=1024 * 1024, sample_seconds=0.01)
        session._kernel = SimpleNamespace(healthy=True)
        session._fault = session._fault_phase = session._fault_errno = None
        session._fence_reason = None
        session._phase = "allocated"
        session._startup_confirmed = False
        session._browser_startup = None
        session._scoped_launch = None
        session._stop = threading.Event()
        return session

    def test_delayed_proxy_dispatch_waits_for_real_cgroup_and_trace(self, tmp_path):
        import os
        import threading

        session = self.fixture(tmp_path)
        trace = session.path / "trace.123"
        populated = threading.Event()

        def startup():
            (session.cgroup / "cgroup.events").write_text("populated 1\n")
            populated.set()

        def traced():
            trace.write_bytes(b"verified trace output")

        first = threading.Timer(0.03, startup)
        second = threading.Timer(0.15, traced)
        first.start()
        second.start()
        try:
            session._confirm_gui_child(os.getpid())
            assert populated.is_set() and trace.is_file()
            assert session._startup_confirmed
        finally:
            first.join()
            second.join()

    def test_proxy_or_empty_cgroup_never_implies_child_started(self, tmp_path, monkeypatch):
        import os

        from potbot.domain.errors import CapabilityUnavailableError
        from potbot.tools import worker_telemetry

        session = self.fixture(tmp_path)
        monkeypatch.setattr(worker_telemetry, "_GUI_STARTUP_TIMEOUT", 0.05)
        # Even good trace bytes cannot stand in for current cgroup membership.
        (session.path / "trace.123").write_bytes(b"trace output")
        with pytest.raises(CapabilityUnavailableError, match="did not confirm"):
            session.start(os.getpid(), confirm_child=True)
        assert not session._startup_confirmed
        assert session._fault_phase == "startup_timeout"

    def test_lost_collector_terminates_admission_without_trace(self, tmp_path):
        import os

        from potbot.domain.errors import CapabilityUnavailableError

        session = self.fixture(tmp_path)
        session._kernel.healthy = False
        with pytest.raises(CapabilityUnavailableError, match="lost its exit collector"):
            session.start(os.getpid(), confirm_child=True)
        assert session._fault_phase == "startup_collector"
        assert not session._startup_confirmed

    def test_first_type_phase_and_errno_are_preserved_without_secret_message(self, tmp_path):
        import errno

        session = self.fixture(tmp_path)

        def broken():
            session._phase = "sample_cgroup"
            raise OSError(errno.EIO, "secret host path")

        session._sample = broken
        session._poll()
        session._record_fault(OSError(errno.ENOSPC, "other secret"), "finish_trace_integrity")
        session.note_fence("audit_lost")
        session.note_fence("operator_lost")
        assert session._fault == "OSError"
        assert session._fault_phase == "sample_cgroup"
        assert session._fault_errno == errno.EIO
        assert session._fence_reason == "audit_lost"


def test_browser_startup_receipt_accepts_only_closed_diagnostic_schema():
    from potbot.tools.worker_telemetry import WorkerMonitorSession
    from potbot.tools.xpra_browser_worker import startup_receipt

    session = object.__new__(WorkerMonitorSession)
    session._browser_startup = None
    failure = startup_receipt("cdp_session", code="os_error", errno=13)
    with pytest.raises(ValueError):
        session.note_browser_startup({**failure, "stderr": "private token"})
    session.note_browser_startup(failure)
    session.note_browser_startup(startup_receipt("ready"))
    assert session._browser_startup == failure


def test_stable_index_resolves_fresh_canonical_receipt(tmp_path):
    from uuid import uuid4

    from potbot.tools.worker_telemetry import _read_active_receipt, _safe_write

    workspace, worker, agent = map(str, (uuid4(), uuid4(), uuid4()))
    home = tmp_path / workspace
    active = home / ".active"
    canonical = home / worker
    active.mkdir(parents=True, mode=0o700)
    canonical.mkdir(mode=0o700)
    common = {
        "workspace_id": workspace,
        "worker_id": worker,
        "agent_id": agent,
        "identity_kind": "agent",
    }
    marker = active / f"{worker}.json"
    _safe_write(marker, {"schema": 2, "kind": "active-worker-index", **common})
    original = marker.read_bytes()
    with pytest.raises(OSError):
        _read_active_receipt(home, marker)  # Index alone proves no live sample.
    for sample in (10, 20):
        live = {"schema": 1, **common, "state": "running", "usage": {"cpu_usec": sample}}
        _safe_write(canonical / "live.json", live)
        assert _read_active_receipt(home, marker) == live
        assert marker.read_bytes() == original
    _safe_write(canonical / "live.json", {**live, "worker_id": str(uuid4())})
    with pytest.raises(ScopeDeniedError, match="canonical receipt"):
        _read_active_receipt(home, marker)


def test_stable_index_refuses_redirected_worker(tmp_path):
    from uuid import uuid4

    from potbot.tools.worker_telemetry import _read_active_receipt, _safe_write

    workspace, worker, agent = map(str, (uuid4(), uuid4(), uuid4()))
    home = tmp_path / workspace
    active = home / ".active"
    active.mkdir(parents=True, mode=0o700)
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    (home / worker).symlink_to(foreign, target_is_directory=True)
    marker = active / f"{worker}.json"
    _safe_write(
        marker,
        {
            "schema": 2,
            "kind": "active-worker-index",
            "workspace_id": workspace,
            "worker_id": worker,
            "agent_id": agent,
            "identity_kind": "agent",
        },
    )
    with pytest.raises(ScopeDeniedError):
        _read_active_receipt(home, marker)


def test_periodic_sample_has_one_durable_write(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4

    from potbot.tools import worker_telemetry as module

    writes = []
    monkeypatch.setattr(module, "_safe_write", lambda path, value: writes.append((path, value)))
    monkeypatch.setattr(module, "_cgroup_usage", lambda _: {"cpu_usec": 1})
    monitor = SimpleNamespace(
        _kernel=SimpleNamespace(healthy=True),
        cgroup=tmp_path,
        _scoped_launch=True,
        _processes={},
        workspace_id=uuid4(),
        agent_id=uuid4(),
        worker_id=uuid4(),
        identity_kind="agent",
        _start_pid=123,
        _startup_confirmed=True,
        _browser_startup=None,
        _live=tmp_path / "live.json",
        path=tmp_path,
        config=SimpleNamespace(max_trace_bytes=100),
    )
    module.WorkerMonitorSession._sample(monitor)
    assert len(writes) == 1 and writes[0][0] == monitor._live
    assert writes[0][1]["state"] == "running"
    assert writes[0][1]["usage"]["cpu_usec"] == 1
    assert monitor._phase == "sample_trace"
