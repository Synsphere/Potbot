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
