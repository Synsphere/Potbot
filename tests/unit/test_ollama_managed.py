"""Explicit managed runner profiles, artifact pins and listener lifecycle."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from potbot import service
from potbot.domain.errors import DomainError
from potbot.models import ollama_managed as manager
from potbot.models import ollama_service as legacy
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.ollama_runner import LocalOllamaRunner


def _write(path: Path, body: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return hashlib.sha256(body).hexdigest()


def _blob(store: Path, body: bytes) -> dict:
    sha = hashlib.sha256(body).hexdigest()
    _write(store / "blobs" / f"sha256-{sha}", body)
    return {"digest": f"sha256:{sha}", "size": len(body)}


@pytest.fixture
def managed(tmp_path, monkeypatch):
    root = tmp_path / "project"
    store = tmp_path / "owner-models"
    binary = root / ".potbot/runtime/ollama" / legacy.BUILD / "app/ollama.exe"
    binary_sha = _write(binary, b"fixture executable")
    monkeypatch.setattr(legacy, "BINARY_SHA256", binary_sha)
    config = _blob(store, b"config")
    layer = _blob(store, b"weights")
    source = json.dumps({"schemaVersion": 2, "config": config, "layers": [layer]}).encode()
    v2 = store / "manifests-v2/ollama.com/library/tiny/latest"
    source_sha = _write(v2, source)
    profile = manager.profile_path(root, 11455)
    runner = LocalOllamaRunner(11455, "gpu")
    policy = root / "providers.json"
    settings = HostedPolicy(
        rules=(RateRule("ollama", "tiny:latest", 0, 0, ("synthesis",), None, source_sha, runner),)
    )
    _write(policy, json.dumps(settings.to_dict()).encode())
    entry = {
        "name": "tiny:latest",
        "source_manifest_sha256": source_sha,
        "local_manifest_sha256": source_sha,
    }
    doc = {
        "runner": runner.to_dict(),
        "binary_sha256": binary_sha,
        "model_store": str(store.resolve()),
        "models": [entry],
    }
    _write(profile, json.dumps(doc).encode())
    return SimpleNamespace(
        root=root.resolve(),
        store=store.resolve(),
        binary=binary,
        profile=profile,
        policy=policy,
        v2=v2,
        source=source,
        source_sha=source_sha,
        layer=layer,
        doc=doc,
        runner=runner,
    )


def test_v2_only_external_store(managed):
    actual = manager.verified_runner(managed.root, managed.policy, 11455)
    assert actual == manager.VerifiedRunner(managed.runner, managed.binary, managed.store)


def test_legacy_wrapper_and_v2_are_both_pinned(managed):
    config = _blob(managed.store, b"legacy config")
    source = _blob(managed.store, managed.source)
    wrapper = json.dumps(
        {"schemaVersion": 2, "config": config, "layers": [managed.layer, source]}
    ).encode()
    path = managed.store / "manifests/registry.ollama.ai/library/tiny/latest"
    managed.doc["models"][0]["local_manifest_sha256"] = _write(path, wrapper)
    _write(managed.profile, json.dumps(managed.doc).encode())
    manager.verified_runner(managed.root, managed.policy, 11455)
    # Legacy-only stores retain a verifiable source manifest blob.
    managed.v2.unlink()
    manager.verified_runner(managed.root, managed.policy, 11455)
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        manager.verified_runner(managed.root, managed.policy, 11455)


@pytest.mark.parametrize(
    "fault",
    [
        "binary",
        "source",
        "local",
        "blob",
        "name",
        "port",
        "device",
        "store",
        "policy",
        "extra",
        "empty",
        "missing_v2",
        "unbound_legacy",
    ],
)
def test_mismatch_never_starts_process(managed, monkeypatch, fault):
    d = managed.doc
    if fault == "binary":
        managed.binary.write_bytes(b"replacement")
    elif fault == "source":
        d["models"][0]["source_manifest_sha256"] = "0" * 64
    elif fault == "local":
        d["models"][0]["local_manifest_sha256"] = "0" * 64
    elif fault == "blob":
        blob = managed.store / "blobs" / managed.layer["digest"].replace(":", "-")
        blob.write_bytes(b"short")
    elif fault == "name":
        d["models"][0]["name"] = "../tiny:latest"
    elif fault == "port":
        d["runner"]["port"] = 11456
    elif fault == "device":
        d["runner"]["device"] = "cpu"
    elif fault == "store":
        d["model_store"] = str(managed.store / ".." / managed.store.name)
    elif fault == "policy":
        _write(managed.policy, json.dumps(HostedPolicy().to_dict()).encode())
    elif fault == "extra":
        d["models"].append({**d["models"][0], "name": "other:latest"})
    elif fault == "empty":
        d["models"] = []
    elif fault == "missing_v2":
        managed.v2.unlink()
    else:
        doc = json.loads(managed.source)
        path = managed.store / "manifests/registry.ollama.ai/library/tiny/latest"
        # A locally pinned legacy wrapper without the matching source layer
        # cannot be substituted even if a valid v2 manifest exists.
        d["models"][0]["local_manifest_sha256"] = _write(path, json.dumps(doc, indent=2).encode())
    _write(managed.profile, json.dumps(d).encode())
    monkeypatch.setattr(
        manager.subprocess, "Popen", lambda *a, **kw: pytest.fail("unverified process launched")
    )
    with pytest.raises((DomainError, OSError, ValueError)):
        manager.serve(managed.root, managed.policy, 11455)


def test_only_exact_profile_ports_discovered(managed):
    assert manager.configured_ports(managed.root, managed.policy) == (11455,)
    _write(manager.profile_path(managed.root, 11456), b"{}")
    assert manager.configured_ports(managed.root, managed.policy) == (11455,)
    managed.profile.unlink()
    assert manager.configured_ports(managed.root, managed.policy) == ()


def test_launcher_is_gpu_loopback_and_does_not_load_or_disclose(managed, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(managed.root))
    monkeypatch.setenv("POTBOT_DSN", "secret")
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    monkeypatch.setattr(manager, "occupied", lambda port: False)
    popen = MagicMock()
    monkeypatch.setattr(manager.subprocess, "Popen", popen)
    manager.serve(managed.root, managed.policy, 11455)
    assert popen.call_args.args == ([str(managed.binary), "serve"],)
    env = popen.call_args.kwargs["env"]
    assert env["OLLAMA_MODELS"] == str(managed.store)
    assert env["OLLAMA_HOST"] == "127.0.0.1:11455"
    assert env["OLLAMA_NO_CLOUD"] == env["OLLAMA_NOPRUNE"] == "1"
    assert env["CUDA_VISIBLE_DEVICES"] == "0"
    assert "OLLAMA_LLM_LIBRARY" not in env and "POTBOT_DSN" not in env


def test_cpu_port_keeps_gpu_disabled(managed, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(managed.root))
    cpu = manager.VerifiedRunner(LocalOllamaRunner(11457, "cpu"), managed.binary, managed.store)
    env = manager.server_environment(managed.root, cpu)
    assert env["OLLAMA_HOST"] == "127.0.0.1:11457"
    assert env["CUDA_VISIBLE_DEVICES"] == "-1"
    assert env["OLLAMA_LLM_LIBRARY"] == "cpu"


def test_occupied_and_failed_child_backoff(managed, monkeypatch):
    delays = []
    monkeypatch.setattr(manager, "occupied", Mock(side_effect=[True, True] + [False] * 6))
    start = Mock(side_effect=[None] + [OSError("offline")] * 5)
    monkeypatch.setattr(manager, "serve", start)
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: 0, sleep=delays.append))
    with pytest.raises(StopIteration):
        manager.supervise(managed.root, managed.policy, 11455)
    assert start.call_count == 6
    assert delays == [1, 2, 4, 8, 16, 32, 60, 60]


def test_bind_race_never_touches_unowned_process(managed, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(managed.root))
    monkeypatch.setattr(manager, "occupied", lambda port: True)
    monkeypatch.setattr(manager.subprocess, "Popen", lambda *a, **kw: pytest.fail("launch"))
    with pytest.raises(ValueError, match="occupied"):
        manager.serve(managed.root, managed.policy, 11455)


@pytest.mark.parametrize("platform", ["nt", "posix"])
@pytest.mark.parametrize("strict", [False, True])
def test_service_owns_and_stops_each_provisioned_runner(managed, monkeypatch, platform, strict):
    config = service.ServiceConfig(str(uuid4()), str(uuid4()), str(managed.policy))
    (managed.root / ".potbot/service").mkdir()
    if strict:
        (managed.root / ".potbot/managed-placement.json").write_text(
            "invalid strict opt-in", encoding="utf-8"
        )
    stopped = Mock()
    stopped.is_set.side_effect = lambda: stopped.wait.called
    launches = {}
    launch_envs = {}

    def launch(cmd, **kwargs):
        child = Mock(pid=1, stdout=[])
        child.poll.return_value = None
        launches[tuple(cmd)] = child
        launch_envs[tuple(cmd)] = kwargs["env"]
        return child

    from potbot import instance
    from potbot.models.owner_pin_registry import _SIGNER, _TRUST

    monkeypatch.setattr(instance, "runtime_home", lambda: managed.root / "private-runtime")
    monkeypatch.setattr(
        service,
        "os",
        SimpleNamespace(name=platform, environ={_SIGNER: "untrusted", _TRUST: "untrusted"}),
    )
    monkeypatch.setattr(service, "credential_profile", lambda: config.credential_profile)
    monkeypatch.setattr(service, "project_root", lambda: managed.root)
    monkeypatch.setattr(service, "_service_command", lambda: ["python", "-m"])
    monkeypatch.setattr(service, "EventLogger", Mock())
    monkeypatch.setattr(
        service, "subprocess", SimpleNamespace(Popen=launch, PIPE=-1, DEVNULL=-3, STDOUT=-2)
    )
    assert (
        service._supervise_owned(config, SimpleNamespace(stopped=stopped, check_stop=Mock())) == 0
    )
    cmd = (
        "python",
        "-m",
        "potbot.models.ollama_managed",
        "--provider-policy",
        str(managed.policy),
        "--port",
        "11455",
    )
    assert (cmd in launches) == (platform == "nt" and not strict)
    if strict:
        assert all(
            "ollama_managed" not in str(command) and "ollama_service" not in str(command)
            for command in launches
        )
        assert all(
            env.get("POTBOT_MANAGED_PLACEMENT_REQUIRED") == "1" for env in launch_envs.values()
        )
    if platform == "nt" and not strict:
        assert next(iter(launches)) == cmd
        launches[cmd].terminate.assert_called_once()
        assert launch_envs[cmd][_SIGNER] != "untrusted"
        assert _TRUST not in launch_envs[cmd]
        readers = [env for command, env in launch_envs.items() if "potbot.startup" in command]
        assert readers and all(_TRUST in env and _SIGNER not in env for env in readers)
    else:
        assert all(_SIGNER not in env and _TRUST not in env for env in launch_envs.values())


def test_managed_child_owner_publication_uses_exact_profile_and_revokes_on_exit(
    managed, monkeypatch
):
    from dataclasses import replace

    from potbot.models.ollama_generation_profile import LocalGenerationProfile
    from potbot.models.owner_pin_registry import _SIGNER

    policy = HostedPolicy.read(managed.policy)
    generation = LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9)
    updated = replace(policy, rules=(replace(policy.rules[0], ollama_generation=generation),))
    managed.policy.write_text(json.dumps(updated.to_dict()), encoding="utf-8")
    monkeypatch.setenv("SystemRoot", str(managed.root))
    monkeypatch.setenv(_SIGNER, "test_signer_not_for_ollama")
    monkeypatch.setattr(manager, "occupied", lambda port: False)
    popen = MagicMock()
    child = popen.return_value.__enter__.return_value
    child.pid = 42
    child.wait.return_value = 0
    publisher = Mock()
    monkeypatch.setattr(manager.subprocess, "Popen", popen)
    manager.serve(managed.root, managed.policy, 11455, publisher)
    args = publisher.publish.call_args.args
    assert args[:4] == (managed.runner, 42, managed.binary, legacy.BINARY_SHA256)
    assert len(args[4]) == 64 and args[5][0].generation == generation
    assert args[5][0].manifest == managed.source_sha
    publisher.revoke.assert_called_once()
    assert _SIGNER not in popen.call_args.kwargs["env"]
    assert publisher.mock_calls[0][0] == "publish" and publisher.mock_calls[-1][0] == "revoke"


def test_unpinned_profile_keeps_listener_but_does_not_publish_owner(managed, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(managed.root))
    monkeypatch.setattr(manager, "occupied", lambda port: False)
    popen = MagicMock()
    publisher = Mock()
    monkeypatch.setattr(manager.subprocess, "Popen", popen)
    manager.serve(managed.root, managed.policy, 11455, publisher)
    popen.assert_called_once()
    publisher.publish.assert_not_called()
    publisher.revoke.assert_called_once()
