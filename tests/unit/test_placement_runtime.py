"""Explicit strict mode refuses raw local execution before network access."""

import json
from unittest.mock import Mock

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.models import placement_runtime as runtime
from potbot.models.providers.contracts import ProviderAPIError, ProviderRequest, ProviderSelection
from potbot.models.providers.ollama_cpu import _prepare_model


def test_readonly_status_disabled_missing_and_invalid(tmp_path, monkeypatch):
    monkeypatch.delenv(runtime.REQUIRED_ENV, raising=False)
    assert runtime.status(tmp_path).state == "disabled"
    assert not runtime.strict_required(tmp_path)
    path = tmp_path / runtime.CONFIG
    path.parent.mkdir()
    path.write_text("bad", encoding="utf-8")
    state = runtime.status(tmp_path)
    assert state.required and state.reason == "invalid_managed_placement_configuration"
    with pytest.raises(ScopeDeniedError):
        runtime.require_raw_local_allowed(tmp_path)


def test_explicit_native_broker_config_blocks_without_fake_idle_proof(tmp_path, monkeypatch):
    monkeypatch.delenv(runtime.REQUIRED_ENV, raising=False)
    floors = (tmp_path / "floors.json").resolve()
    floors.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "entries": [
                    {
                        "runner": {"port": 11455, "device": "gpu"},
                        "model": "fixture:latest",
                        "manifest_sha256": "a" * 64,
                        "generation_sha256": "b" * 64,
                        "ram_floor_mib": 12288,
                        "vram_floor_mib": 4800,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / runtime.CONFIG
    path.parent.mkdir()
    doc = {
        "schema_version": 1,
        "enabled": True,
        "backend": "native_loopback",
        "floor_catalogue": str(floors),
        "nvidia": None,
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert runtime.status(tmp_path).reason == "backend_isolation_unproven"
    assert not runtime.status(tmp_path).view()["automatic_loading_enabled"]
    doc["backend"] = "private_stdio_v1"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert runtime.status(tmp_path).reason == "private_runtime_unregistered_or_unqualified"


def test_raw_provider_and_benchmark_guard_before_transport(monkeypatch):
    from potbot.evaluation.agentic_ollama_transport import generate_ollama

    monkeypatch.setenv(runtime.REQUIRED_ENV, "1")
    raw = Mock()
    request = ProviderRequest(
        ProviderSelection("ollama", "fixture:latest"), "fixture", ollama_manifest_sha256="a" * 64
    )
    with pytest.raises(ProviderAPIError, match="managed_placement_broker_required"):
        _prepare_model(raw, request, lambda: False)
    raw.assert_not_called()
    with pytest.raises(ScopeDeniedError, match="raw local model execution is held"):
        generate_ollama(Mock(), Mock(), raw)
    raw.assert_not_called()
