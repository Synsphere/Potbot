"""Smoke guard tests only; never contact listeners, GPU processes or models."""

from __future__ import annotations

import importlib.util
import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[2] / "native" / "placement_llama" / "smoke.py"
spec = importlib.util.spec_from_file_location("private_llama_smoke_test", SOURCE)
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_cold_floor_stops_before_any_child_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "free_ram", lambda: 13.66)
    monkeypatch.setattr(module.shutil, "disk_usage", lambda _: SimpleNamespace(free=32 * 2**30))
    monkeypatch.setattr(module, "model_residents", lambda: {"11453": 0})
    monkeypatch.setattr(module, "gpu_pids", lambda: set())
    monkeypatch.setattr(module, "gpu_compute_names", lambda _: {})
    popen = Mock()
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    receipt = tmp_path / "receipt"
    receipt.mkdir()
    module.Smoke(receipt, tmp_path / "unused-manifest").run()
    rows = json.loads((receipt / "receipt.json").read_text())
    assert rows[0]["blockers"] == ["cold_ram_floor"]
    popen.assert_not_called()


def test_only_known_listeners_contacted_and_timeout_is_unknown(monkeypatch):
    monkeypatch.setattr(module, "listening_ports", lambda: {11453})
    request = Mock(side_effect=urllib.error.URLError("fixture timeout"))
    monkeypatch.setattr(
        module.urllib.request, "build_opener", lambda *_: SimpleNamespace(open=request)
    )
    result = module.model_residents()
    assert result["11453"] == "unknown"
    assert result["11457"] == "not_listening"
    request.assert_called_once_with("http://127.0.0.1:11453/api/ps", timeout=2)


def test_unverified_listener_table_fails_closed(monkeypatch):
    def broken():
        raise RuntimeError("unverified")

    monkeypatch.setattr(module, "listening_ports", broken)
    request = Mock()
    monkeypatch.setattr(module.urllib.request, "build_opener", request)
    assert set(module.model_residents().values()) == {"unknown"}
    request.assert_not_called()
