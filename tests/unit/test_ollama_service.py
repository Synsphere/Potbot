"""Windows Home CPU service lifecycle and the no-replay generation boundary."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from potbot import service
from potbot.models import ollama_service as manager
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers import ollama_cpu
from potbot.models.providers.contracts import ProviderAPIError

PIN = "1" * 64
MODEL = "tiny:latest"
POLICY = HostedPolicy(rules=(RateRule("ollama", MODEL, 0, 0, ("reasoning",), None, PIN),))


@pytest.fixture
def provisioned(tmp_path, monkeypatch):
    home = tmp_path / ".potbot"
    binary = home / "runtime/ollama" / manager.BUILD / "app/ollama.exe"
    manifest = tmp_path / "models/ollama-cpu/manifests/registry.ollama.ai/library/tiny/latest"
    profile = home / "local-cpu-research/runtime.json"
    for path in binary, manifest, profile:
        path.parent.mkdir(parents=True)
    binary.write_bytes(b"test executable")
    manifest.write_bytes(b"local manifest")
    sha = hashlib.sha256(binary.read_bytes()).hexdigest()
    monkeypatch.setattr(manager, "BINARY_SHA256", sha)
    profile.write_text(
        json.dumps(
            {
                "binary_sha256": sha,
                "origin": "http://127.0.0.1:11438",
                "models": [
                    {
                        "name": MODEL,
                        "source_manifest_sha256": PIN,
                        "local_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                    }
                ],
            }
        )
    )
    policy = tmp_path / "providers.json"
    policy.write_text(json.dumps(POLICY.to_dict()))
    return profile, binary, manifest, policy


@pytest.mark.parametrize(
    "fault", ["executable", "local", "source", "path", "origin", "empty", "policy"]
)
def test_rejects_unverified_launch(tmp_path, provisioned, fault, monkeypatch):
    profile, binary, manifest, policy = provisioned
    assert manager.verified_binary(tmp_path, policy) == binary
    doc = json.loads(profile.read_bytes())
    if fault == "executable":
        binary.write_bytes(b"replacement")
        doc["binary_sha256"] = manager._digest(binary)
    elif fault == "local":
        manifest.write_bytes(b"other")
    elif fault == "source":
        doc["models"][0]["source_manifest_sha256"] = "0" * 64
    elif fault == "path":
        doc["models"][0]["name"] = "../tiny:latest"
    elif fault == "origin":
        doc["origin"] = "http://127.0.0.1:9999"
    elif fault == "empty":
        doc["models"] = []
    else:
        policy.write_text(json.dumps(HostedPolicy().to_dict()))
    profile.write_text(json.dumps(doc))
    monkeypatch.setattr(manager.subprocess, "Popen", lambda *a, **kw: pytest.fail("launched"))
    with pytest.raises((ValueError, manager.DomainError)):
        manager.serve(tmp_path, policy)


def test_pinned_cpu_launch_does_not_pass_service_credentials(tmp_path, provisioned, monkeypatch):
    _, binary, _, policy = provisioned
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setenv("POTBOT_DSN", "secret")
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11434")
    from unittest.mock import MagicMock

    launch = MagicMock()
    monkeypatch.setattr(manager.subprocess, "Popen", launch)
    manager.serve(tmp_path, policy)
    assert launch.call_args.args == ([str(binary), "serve"],)
    env = launch.call_args.kwargs["env"]
    assert env["OLLAMA_MODELS"] == str(tmp_path / "models/ollama-cpu")
    assert env["OLLAMA_HOST"] == "127.0.0.1:11438"
    assert env["CUDA_VISIBLE_DEVICES"] == "-1" and env["OLLAMA_NO_CLOUD"] == "1"
    assert env["TEMP"] == str(tmp_path / ".potbot/local-cpu-research/tmp")
    assert "POTBOT_DSN" not in env


def test_occupied_port_then_exit_and_repeated_failures_back_off(tmp_path, monkeypatch):
    delays = []
    launch = Mock(side_effect=[None, *(OSError("offline") for _ in range(7))])
    monkeypatch.setattr(manager, "occupied", Mock(side_effect=[True, True] + [False] * 8))
    monkeypatch.setattr(manager, "serve", launch)
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: 0, sleep=delays.append))
    with pytest.raises(StopIteration):
        manager.supervise(tmp_path, tmp_path / "providers.json")
    assert delays == [2, 2, 1, 2, 4, 8, 16, 32, 60, 60]
    assert launch.call_count == 8


@pytest.mark.parametrize(
    ("platform", "profile", "managed"),
    [("nt", True, True), ("nt", False, False), ("posix", True, False)],
)
def test_home_launch_and_shutdown(tmp_path, monkeypatch, platform, profile, managed):
    config = service.ServiceConfig(str(uuid4()), str(uuid4()), str(tmp_path / "policy"))
    if profile:
        path = tmp_path / ".potbot/local-cpu-research/runtime.json"
        path.parent.mkdir(parents=True)
        path.write_text("{}")
    # The simulated platform must not select a restrictive Windows ACL for
    # the temporary service home. Inherit the fixture parent's permissions.
    (tmp_path / ".potbot/service").mkdir(parents=True)
    stopped = Mock()
    stopped.is_set.side_effect = lambda: stopped.wait.called
    launches = {}

    def launch(cmd, **kwargs):
        child = Mock(pid=1, stdout=[])
        child.poll.return_value = None
        launches[tuple(cmd)] = child
        return child

    monkeypatch.setattr(service, "os", SimpleNamespace(name=platform, environ={}))
    monkeypatch.setattr(service, "credential_profile", lambda: config.credential_profile)
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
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
        "potbot.models.ollama_service",
        "--provider-policy",
        config.provider_policy,
    )
    assert (cmd in launches) == managed
    if managed:
        assert next(iter(launches)) == cmd
        launches[cmd].terminate.assert_called_once()
    assert any("worker" in c for c in launches)


def test_cold_registry_recovers_but_generation_is_never_replayed(monkeypatch):
    request, _, _ = POLICY.request(
        {"provider": "ollama", "model": MODEL, "role": "reasoning"}, {"prompt": "facts"}
    )
    clock = [0.0]

    def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr(
        ollama_cpu, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
    )
    calls = []

    def handle(incoming):
        path = incoming.url.path
        calls.append(path)
        if clock[0] < 6 or path == "/api/chat":
            raise httpx.ConnectError("offline", request=incoming)
        return httpx.Response(
            200, json={"models": [{"name": MODEL, "digest": PIN, "size_vram": 0}]}
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ProviderAPIError) as failure:
            list(ollama_cpu.ollama_cpu_events(client, request, lambda: False))
    assert failure.value.dispatched
    assert calls.count("/api/tags") > 3
    assert calls[-2:] == ["/api/ps", "/api/chat"] and calls.count("/api/chat") == 1
    assert 6 <= clock[0] <= ollama_cpu.REGISTRY_SECONDS
