"""No real model is loaded by these protocol contract tests."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "native" / "placement_llama" / "worker.py"
spec = importlib.util.spec_from_file_location("private_llama_worker_test", SOURCE)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def fixture(tmp_path):
    path = tmp_path / "fixture.gguf"
    path.write_bytes(b"GGUF synthetic non-model file")
    mock = Mock()
    mock.load.return_value = 1234
    mock.generate.return_value = ("fixture answer", 3, 2, "stop")
    manifest = {
        "profile": module.PROFILE,
        "name": "private-llamacpp:fixture",
        "gguf": str(path.resolve()),
        "gguf_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "context": 2048,
        "threads": 2,
        "seed": 7,
        "bridge": "",
        "bridge_sha256": "",
        "dlls": {},
    }
    worker = module.Worker(manifest, mock)
    load = {
        "model": worker.name,
        "stream": False,
        "messages": [],
        "keep_alive": "60s",
        "options": dict(worker.options),
    }
    generation = {
        **load,
        "messages": [{"role": "user", "content": "fixture question"}],
        "options": {**worker.options, "temperature": 0.0, "seed": 7, "num_predict": 32},
        "think": False,
    }
    unload = {k: v for k, v in load.items() if k != "options"}
    unload["keep_alive"] = 0
    try:
        yield worker, mock, path, load, generation, unload
    finally:
        worker.close_model()


def call(worker, body):
    return worker.handle("POST", "/api/chat", json.dumps(body).encode())


def test_explicit_lifecycle_and_profile_identity(fixture):
    worker, mock, path, load, generation, unload = fixture
    assert worker.handle("GET", "/api/version", b"") == {"version": module.PROFILE}
    assert worker.handle("GET", "/api/ps", b"") == {"models": []}
    assert len(worker.handle("GET", "/api/tags", b"")["models"]) == 1
    mock.load.assert_not_called()
    with pytest.raises(ValueError, match="invalid_generation"):
        call(worker, generation)
    assert call(worker, load)["done_reason"] == "load"
    mock.load.assert_called_once_with(path.resolve(), 2048, 2)
    assert worker.handle("GET", "/api/ps", b"")["models"][0]["size_vram"] == 0
    assert call(worker, generation)["message"]["content"] == "fixture answer"
    assert call(worker, generation)["prompt_eval_count"] == 3
    mock.load.assert_called_once()
    assert call(worker, unload)["done_reason"] == "unload"
    assert worker.handle("GET", "/api/ps", b"") == {"models": []}
    assert worker.model_lock is None
    assert call(worker, load)["done_reason"] == "load"
    assert mock.load.call_count == 2


@pytest.mark.parametrize(
    "changed", [{"num_gpu": 1}, {"num_gpu": False}, {"num_thread": 3}, {"num_ctx": 4096}]
)
def test_reject_changed_load_profile(fixture, changed):
    worker, mock, _, load, _, _ = fixture
    load["options"].update(changed)
    with pytest.raises(ValueError, match="invalid_load"):
        call(worker, load)
    mock.load.assert_not_called()


def test_changed_artifact_not_loaded(fixture):
    worker, mock, path, load, _, _ = fixture
    path.write_bytes(b"unexpected artifact")
    with pytest.raises(ValueError, match="artifact_digest_mismatch"):
        call(worker, load)
    mock.load.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"model": "ollama:existing"},
        {"think": True},
        {"format": "json"},
        {"stream": True},
        {"messages": [{"role": "assistant", "content": "no"}]},
        {"messages": [{"role": "user", "content": "bad\x00text"}]},
    ],
)
def test_reject_incompatible_generation(fixture, change):
    worker, mock, _, load, generation, _ = fixture
    call(worker, load)
    with pytest.raises(ValueError):
        call(worker, {**generation, **change})
    mock.generate.assert_not_called()


def test_unknown_and_duplicate_operations_rejected(fixture):
    worker, mock, _, load, _, _ = fixture
    with pytest.raises(ValueError):
        worker.handle("POST", "/api/pull", b"{}")
    with pytest.raises(ValueError, match="duplicate_field"):
        worker.handle("POST", "/api/chat", b'{"model":"x","model":"y"}')
    mock.load.assert_not_called()
    call(worker, load)
    with pytest.raises(ValueError, match="invalid_load"):
        call(worker, load)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows deny-write/delete handles")
def test_active_model_pin_denies_write_until_unload(fixture):
    worker, _, path, load, _, unload = fixture
    call(worker, load)
    with pytest.raises(PermissionError):
        path.write_bytes(b"denied during fixture load")
    call(worker, unload)
    path.write_bytes(b"permitted after release")


def test_read_in_place_exact_content_addressed_blob(tmp_path):
    payload = b"GGUF synthetic only"
    digest = hashlib.sha256(payload).hexdigest()
    original = tmp_path / ("sha256-" + digest)
    original.write_bytes(payload)
    manifest = {
        "profile": module.PROFILE,
        "name": "private-llamacpp:fixture",
        "gguf": str(original.resolve()),
        "gguf_sha256": digest,
        "context": 2048,
        "threads": 2,
        "seed": 7,
        "bridge": "",
        "bridge_sha256": "",
        "dlls": {},
    }
    engine = Mock()
    engine.load.return_value = 123
    worker = module.Worker(manifest, engine)
    try:
        call(
            worker,
            {
                "model": worker.name,
                "stream": False,
                "messages": [],
                "keep_alive": "60s",
                "options": worker.options,
            },
        )
        engine.load.assert_called_once_with(original.resolve(), 2048, 2)
    finally:
        worker.close_model()
    manifest["gguf_sha256"] = "a" * 64
    with pytest.raises(ValueError, match="single_gguf_required"):
        module.Worker(manifest, engine)


def test_non_gguf_with_correct_hash_is_rejected(fixture):
    worker, mock, path, load, _, _ = fixture
    path.write_bytes(b"invalid magic")
    worker.digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="invalid_gguf_magic"):
        call(worker, load)
    mock.load.assert_not_called()


def test_native_bridge_unload_releases_weights_without_destroying_runtime():
    bridge = module.Bridge.__new__(module.Bridge)
    bridge.engine = 123
    bridge.lib = Mock()
    bridge.lib.pb_unload.return_value = 1
    bridge.unload()
    bridge.unload()
    assert bridge.engine == 123
    assert bridge.lib.pb_unload.call_count == 2
    bridge.lib.pb_destroy.assert_not_called()
    bridge.close()
    bridge.close()
    bridge.lib.pb_destroy.assert_called_once_with(123)
    assert bridge.engine is None
