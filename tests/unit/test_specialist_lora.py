from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, StateMismatchError
from potbot.evaluation.local_campaign import pinned_specialist
from potbot.evaluation.sandbox_llama_runtime import (
    LlamaSandboxSettings,
    SandboxLlamaServer,
)
from potbot.evaluation.specialist_lora import SpecialistLora


def fixture_entry(tmp_path: Path) -> dict:
    base = tmp_path / "base.gguf"
    base.write_bytes(b"GGUF exact base checkpoint")
    lora = tmp_path / "adapter.gguf"
    lora.write_bytes(b"GGUF exact adapter")
    base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
    return {
        "id": "specialist-fixture",
        "runtime": "llama.cpp",
        "weights_path": str(base),
        "weights_bytes": base.stat().st_size,
        "weights_sha256": base_sha,
        "lora": {
            "path": str(lora),
            "bytes": lora.stat().st_size,
            "sha256": hashlib.sha256(lora.read_bytes()).hexdigest(),
            "base_sha256": base_sha,
            "scale_milli": 750,
        },
    }


def test_offline_campaign_cli_and_composite_identity(tmp_path: Path) -> None:
    entry = fixture_entry(tmp_path)
    adapter = SpecialistLora.for_model(entry)
    assert adapter is not None and adapter.scale == "0.750"
    assert adapter.identity != entry["weights_sha256"]
    assert replace(adapter, scale_milli=751).identity != adapter.identity
    assert replace(adapter, sha256="c" * 64).identity != adapter.identity
    assert replace(adapter, base_sha256="d" * 64).identity != adapter.identity
    assert replace(adapter, path=tmp_path / "same-artifact.gguf").identity == adapter.identity
    with pytest.raises(StateMismatchError, match="composite"):
        pinned_specialist(entry)
    entry["identity_sha256"] = adapter.identity
    assert pinned_specialist(entry) == adapter

    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"models": [entry]}), encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "potbot.evaluation.local_campaign",
        "--plan",
        str(plan),
        "--check-specialist-inputs",
    ]
    ran = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
    assert ran.returncode == 0, ran.stderr
    info = json.loads(ran.stdout)
    assert info["network_started"] is info["qualified"] is False
    assert info["models"][0]["identity_sha256"] == adapter.identity
    assert info["models"][0]["configured_identity_matches"] is True
    assert str(tmp_path) not in ran.stdout
    adapter.path.write_bytes(b"GGUF exact adaptEr")
    rejected = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
    assert rejected.returncode != 0 and "hash differs" in rejected.stderr


@pytest.mark.parametrize("case", ["base", "bool", "unsupported", "flag"])
def test_invalid_specialist_configuration(tmp_path: Path, case: str) -> None:
    entry = fixture_entry(tmp_path)
    if case == "base":
        entry["lora"]["base_sha256"] = "1" * 64
    elif case == "bool":
        entry["lora"]["scale_milli"] = True
    elif case == "unsupported":
        entry["runtime"] = "vllm"
    elif case == "flag":
        entry["lora"]["extra_args"] = ["--lora-init-without-apply"]
    with pytest.raises(InvalidInputError):
        SpecialistLora.for_model(entry)


def test_loaded_adapter_attestation_and_read_only_mount(tmp_path: Path, monkeypatch) -> None:
    entry = fixture_entry(tmp_path)
    adapter = SpecialistLora.for_model(entry)
    assert adapter is not None
    server = object.__new__(SandboxLlamaServer)
    server.adapter = adapter
    server.runtime = tmp_path / "runtime"
    server.model = Path(entry["weights_path"])
    server.executable = server.runtime / "llama-server"
    server.alias = "specialist-fixture"
    server.ipc = tmp_path / "ipc"
    server.settings = LlamaSandboxSettings()
    monkeypatch.setattr("potbot.evaluation.sandbox_llama_runtime._seccomp_fd", lambda **_: 15)
    argv, descriptor = server._launch(["/runtime/llama-server"])
    assert descriptor == 15
    index = argv.index(str(adapter.path))
    assert argv[index - 1 : index + 2] == ["--ro-bind", str(adapter.path), "/models/adapter.gguf"]
    assert "--unshare-all" in argv and "--clearenv" in argv
    assert argv.count(str(adapter.path)) == 1
    adapted = server._command()
    assert adapted[-2:] == ["--lora-scaled", "/models/adapter.gguf:0.750"]
    server.adapter = None
    assert server._command() == adapted[:-2]
    server.adapter = adapter

    def reply(method, route, payload, *, timeout):
        assert (method, route, payload) == ("GET", "/lora-adapters", None)
        return [{"id": 0, "path": "/models/adapter.gguf", "scale": 0.75}]

    monkeypatch.setattr(server, "_request_json", reply)
    assert server.verify_loaded_adapter()["identity_sha256"] == adapter.identity
    monkeypatch.setattr(
        server,
        "_request_json",
        lambda *a, **k: [{"id": 0, "path": "/models/adapter.gguf", "scale": 0.0}],
    )
    with pytest.raises(CapabilityUnavailableError, match="scale"):
        server.verify_loaded_adapter()
