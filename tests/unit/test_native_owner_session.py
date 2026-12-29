import hashlib
import json
import struct
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.models import native_owner_session as n


def make_gguf(path, duplicate=False, bad_type=False):
    def string(b):
        return struct.pack("<Q", len(b)) + b

    entries = [
        (b"tokenizer.ggml.model", 8, string(b"qwen")),
        (b"tokenizer.ggml.eos_token_id", 4, struct.pack("<I", 248046)),
        (b"tokenizer.chat_template", 8, string(b"fixture")),
    ]
    if duplicate:
        entries.append(entries[0])
    if bad_type:
        entries[-1] = (entries[-1][0], 99, b"")
    data = b"GGUF" + struct.pack("<IQQ", 3, 1, len(entries))
    for key, t, raw in entries:
        data += string(key) + struct.pack("<I", t) + raw
    path.write_bytes(data)
    expected = {
        key.decode(): hashlib.sha256(struct.pack("<I", t) + raw).hexdigest()
        for key, t, raw in entries[:2]
    }
    return hashlib.sha256(
        json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest(), hashlib.sha256(b"fixture").hexdigest()


def test_raw_tokenizer_exact_hash(tmp_path):
    p = tmp_path / "f.gguf"
    want = make_gguf(p)
    assert n._tokenizer(p) == want


@pytest.mark.parametrize("mode", ["duplicate", "bad_type", "truncated"])
def test_tokenizer_rejects_invalid_metadata(tmp_path, mode):
    p = tmp_path / "f.gguf"
    make_gguf(p, duplicate=mode == "duplicate", bad_type=mode == "bad_type")
    if mode == "truncated":
        p.write_bytes(p.read_bytes()[:-1])
    with pytest.raises(InvalidInputError):
        n._tokenizer(p)


def config(tmp_path):
    b = tmp_path / "runner.exe"
    b.write_bytes(b"fixture")
    g = tmp_path / "fixture.gguf"
    g.write_bytes(b"fixture")
    private = tmp_path / "private"
    private.mkdir()
    temp = tmp_path / "temp"
    temp.mkdir()
    return n.NativeOwnerConfig(b, g, private, temp)


def test_config_strict_exact_host_fields(tmp_path):
    c = config(tmp_path)
    d = {k: str(getattr(c, k)) for k in ("binary", "gguf", "private_root", "temp")}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(d))
    assert n.NativeOwnerConfig.read(p) == c
    p.write_text(json.dumps({**d, "resource_policy": "no_conservative_memory_floors"}))
    with pytest.raises(InvalidInputError):
        n.NativeOwnerConfig.read(p)


def test_config_rejects_relative_or_missing(tmp_path):
    c = config(tmp_path)
    d = {k: str(getattr(c, k)) for k in ("binary", "gguf", "private_root", "temp")}
    p = tmp_path / "config.json"
    p.write_text(json.dumps({**d, "gguf": "relative.gguf"}))
    with pytest.raises(InvalidInputError):
        n.NativeOwnerConfig.read(p)


def test_cold_guard_unavailable_never_spawns(monkeypatch, tmp_path):
    c = config(tmp_path)
    monkeypatch.setattr(n, "_private_acl", lambda p: None)
    monkeypatch.setattr(n.v5, "checked_profile", lambda p: p)
    monkeypatch.setattr(n, "exact_profile_quality", lambda *a, **k: {"eligible": True})
    monkeypatch.setattr(n, "reserve_gpu_placement", nullcontext)

    def deny():
        raise InvalidInputError("guard")

    monkeypatch.setattr(n.guard, "cold_admission", deny)

    def fail(*args, **kwargs):
        pytest.fail("must not spawn")

    monkeypatch.setattr(n.subprocess, "Popen", fail)
    with pytest.raises(n.NativeOwnerUnavailable):
        n.start_owned_native(c, {"base_native_profile": {"model": {}, "runtime": {}}})


def test_wrong_quality_never_reserves(monkeypatch, tmp_path):
    c = config(tmp_path)
    monkeypatch.setattr(n, "_private_acl", lambda p: None)
    monkeypatch.setattr(n.v5, "checked_profile", lambda p: p)
    monkeypatch.setattr(n, "exact_profile_quality", lambda *a, **k: None)

    def fail():
        pytest.fail("must not reserve")

    monkeypatch.setattr(n, "reserve_gpu_placement", fail)
    with pytest.raises(n.NativeOwnerUnavailable):
        n.start_owned_native(c, {})


def test_owned_close_idempotent(monkeypatch, tmp_path):
    c = config(tmp_path)
    calls = []
    monkeypatch.setattr(n, "_stop", lambda proc: calls.append(proc))
    proc = object()
    session = n.NativeOwnerSession(
        proc,
        object(),
        frozenset(),
        {},
        {},
        {},
        "",
        c.private_root / "log",
        c.binary,
        c.gguf,
    )
    session.close()
    session.close()
    assert calls == [proc]
    with pytest.raises(InvalidInputError):
        session.guard()


def test_close_failure_not_silently_closed(monkeypatch, tmp_path):
    c = config(tmp_path)
    calls = []

    def stop(proc):
        calls.append(proc)
        if len(calls) == 1:
            raise OSError("stop")

    monkeypatch.setattr(n, "_stop", stop)
    proc = object()
    session = n.NativeOwnerSession(
        proc,
        object(),
        frozenset(),
        {},
        {},
        {},
        "",
        c.private_root / "log",
        c.binary,
        c.gguf,
    )
    with pytest.raises(OSError):
        session.close()
    session.close()
    assert calls == [proc, proc]


def test_stop_uses_owned_handle_only():
    calls = []
    proc = SimpleNamespace(
        poll=lambda: None,
        terminate=lambda: calls.append("terminate"),
        wait=lambda **k: calls.append("wait"),
    )
    n._stop(proc)
    assert calls == ["terminate", "wait"]


def test_session_retains_reservation_until_exact_cleanup(monkeypatch, tmp_path):
    import threading
    from contextlib import ExitStack

    c = config(tmp_path)
    events = []
    monkeypatch.setattr(n, "_stop", lambda proc: events.append("stop"))
    job = SimpleNamespace(close=lambda: events.append("job-close"))
    session = n.NativeOwnerSession(
        object(),
        object(),
        frozenset(),
        {},
        {},
        {},
        "",
        c.private_root / "log",
        c.binary,
        c.gguf,
        job,
    )
    with ExitStack() as stack:
        stack.callback(lambda: events.append("release"))
        session._reservation = stack.pop_all()
    assert events == []
    failures = []

    def foreign():
        try:
            session.close()
        except InvalidInputError:
            failures.append("foreign")

    t = threading.Thread(target=foreign)
    t.start()
    t.join()
    assert failures == ["foreign"] and events == []
    session.close()
    assert events == ["stop", "job-close", "release"]


def test_reservation_not_released_when_child_cleanup_is_uncertain(monkeypatch, tmp_path):
    from contextlib import ExitStack

    c = config(tmp_path)
    events = []

    def stop(proc):
        events.append("stop")
        if len(events) == 1:
            raise OSError("uncertain")

    monkeypatch.setattr(n, "_stop", stop)
    job = SimpleNamespace(close=lambda: events.append("job-close"))
    session = n.NativeOwnerSession(
        object(),
        object(),
        frozenset(),
        {},
        {},
        {},
        "",
        c.private_root / "log",
        c.binary,
        c.gguf,
        job,
    )
    with ExitStack() as stack:
        stack.callback(lambda: events.append("release"))
        session._reservation = stack.pop_all()
    with pytest.raises(OSError):
        session.close()
    assert events == ["stop", "job-close"]
    session.close()
    assert events == ["stop", "job-close", "stop", "job-close", "release"]


def test_live_guard_rejects_changed_gguf_before_resource_probe(monkeypatch, tmp_path):
    c = config(tmp_path)
    process = SimpleNamespace(poll=lambda: None)
    session = n.NativeOwnerSession(
        process,
        object(),
        frozenset(),
        {},
        {},
        {},
        "",
        c.private_root / "log",
        c.binary,
        c.gguf,
    )
    c.gguf.write_bytes(b"changed bytes")
    monkeypatch.setattr(
        n.guard,
        "resident_admission",
        lambda *a, **k: pytest.fail("changed artifact must fail before resource probe"),
    )
    with pytest.raises(InvalidInputError, match="GGUF artifact changed"):
        session.guard()


def test_suspended_peb_does_not_require_cim_and_live_missing_is_rejected(monkeypatch, tmp_path):
    c = config(tmp_path)
    owner = SimpleNamespace(pid=123, cmdline=lambda: [str(c.binary), "--help"])

    def fail(*args, **kwargs):
        pytest.fail("suspended PEB must not consult CIM")

    monkeypatch.setattr(n.subprocess, "check_output", fail)
    assert n._peb_argv(owner) == [str(c.binary), "--help"]
    monkeypatch.setattr(
        n.subprocess,
        "check_output",
        lambda *a, **k: json.dumps({"ProcessId": 123, "ExecutablePath": None, "CommandLine": None}),
    )
    with pytest.raises(InvalidInputError, match="Independent native command owner differs"):
        n._native_argv(owner, c.binary)


def test_startup_failure_diagnostic_omits_error_text_and_paths(tmp_path):
    secret = "private environment and filesystem detail"
    error = OSError(5, secret)
    n._startup_failure(tmp_path.resolve(), "job_assignment", error, True)
    raw = (tmp_path / "startup-failure.json").read_text()
    value = json.loads(raw)
    assert value["stage"] == "job_assignment"
    assert value["error_kind"] in {"OSError", "PermissionError"}
    assert value["errno"] == 5 and value["cleanup_verified"] is True
    assert value["model_request_dispatched"] is False
    assert secret not in raw and str(tmp_path) not in raw


@pytest.mark.skipif(n.sys.platform != "win32", reason="actual Windows model-free process proof")
def test_actual_suspended_then_live_independent_command_in_worker_thread(tmp_path):
    import sys
    import time

    import anyio
    import psutil
    from starlette.concurrency import run_in_threadpool

    def observe():
        binary = n.Path(sys.executable).resolve(strict=True)
        digest = n._digest(binary)
        ready = tmp_path / "ready"
        # Harmless model-free child: write a marker after resume, then wait.
        args = [
            str(binary),
            "-I",
            "-c",
            "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('ready'); time.sleep(15)",
            str(ready),
        ]
        proc = n.subprocess.Popen(
            args,
            stdin=n.subprocess.DEVNULL,
            stdout=n.subprocess.DEVNULL,
            stderr=n.subprocess.DEVNULL,
            creationflags=n.subprocess.CREATE_NO_WINDOW | 4,
        )
        job = None
        try:
            owner = psutil.Process(proc.pid)
            birth = n._owned_birth(proc.pid, binary, digest)
            # Exactly the revised suspended gate: PEB, kernel image and birth.
            assert n._peb_argv(owner) == args
            assert n._owned_birth(proc.pid, binary, digest) == birth
            job = n._OwnedJob(proc.pid, birth, binary, digest)
            owner.resume()
            deadline = time.monotonic() + 5.0
            while not ready.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ready.read_text() == "ready"
            assert n._native_argv(owner, binary) == args
            assert n._owned_birth(proc.pid, binary, digest) == birth
        finally:
            try:
                n._stop(proc)
            finally:
                if job is not None:
                    job.close()
        assert proc.poll() is not None

    async def run():
        await run_in_threadpool(observe)

    anyio.run(run)


def test_spawn_failure_is_scoped_redacted_and_never_proceeds(monkeypatch, tmp_path):
    c = config(tmp_path)
    monkeypatch.setattr(n, "_private_acl", lambda p: None)
    monkeypatch.setattr(n.v5, "checked_profile", lambda p: p)
    monkeypatch.setattr(n, "exact_profile_quality", lambda *a, **k: {"fixture": True})
    monkeypatch.setattr(n, "reserve_gpu_placement", nullcontext)
    monkeypatch.setattr(n.guard, "cold_admission", lambda: SimpleNamespace())
    monkeypatch.setattr(n.collector, "_hash_file", lambda p, x: "1" * 64)
    monkeypatch.setattr(n, "_digest", lambda p: "2" * 64)
    monkeypatch.setattr(n, "_tokenizer", lambda p: ("3" * 64, "4" * 64))
    env = {name: "fixture" for name in n.omp.NAMES}
    monkeypatch.setattr(n, "_initial_environment", lambda c: env)
    rec = {
        "schema": n.omp.ENV,
        "source": n._SOURCE,
        "explicit_allowlist_names": list(n.omp.NAMES),
        "observed_entries": [
            {"name": name, "value_sha256": n._sha(env[name])} for name in n.omp.NAMES
        ],
        "runtime_additions": {
            "kmp_blocktime_value_sha256": n.omp.BLOCKTIME_SHA256,
            "libomp_sha256": n.omp.LIBOMP_SHA256,
            "registration_rule": n.omp.RULE,
        },
    }
    profile = {
        "base_native_profile": {
            "model": {
                "gguf_bytes": 7,
                "gguf_sha256": "1" * 64,
                "tokenizer_sha256": "3" * 64,
                "chat_template_sha256": "4" * 64,
            },
            "runtime": {"binary_sha256": "2" * 64, "environment_sha256": n.content_hash(rec)},
            "native_token_integrity": {
                "launch_descriptor": {"argv": ["--model", "@VERIFIED_GGUF_PATH@"]}
            },
        }
    }

    def fail(*args, **kwargs):
        raise OSError(5, "private launcher error text")

    monkeypatch.setattr(n.subprocess, "Popen", fail)
    with pytest.raises(n.NativeOwnerStartupError, match="Managed native owner startup"):
        n.start_owned_native(c, profile)
    paths = list(c.private_root.glob("native-owner-*/startup-failure.json"))
    assert len(paths) == 1
    raw = paths[0].read_text()
    assert "private launcher error text" not in raw
    value = json.loads(raw)
    assert value["stage"] == "spawn_suspended"
    assert value["cleanup_verified"] is True and value["model_request_dispatched"] is False
