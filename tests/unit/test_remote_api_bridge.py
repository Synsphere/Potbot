"""Portable Windows/WSL message and account-selection contracts with synthetic peers."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot import service
from potbot.controller import remote_applications
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    CapabilityUnavailableError,
    IndeterminateExecutionError,
    InvalidInputError,
    ScopeDeniedError,
)
from potbot.domain.serialization import canonical_json
from potbot.syn_release import remote_api_bridge as module
from potbot.syn_release import remote_broker
from potbot.tools import native_remote_profile
from potbot.tools.native_remote_profile import NativeRemoteProfile
from potbot.tools.native_workspace_executor import NativeOperation


@pytest.fixture
def bridge(monkeypatch):
    context = WorkspaceContext(uuid4(), uuid4())
    settings = module.BridgeSettings.parse(
        {
            "profile": module.CONFIG,
            "workspace_id": str(context.workspace_id),
            "principal_id": str(context.principal_id),
            "installation_id": "12" * 16,
            "controller_sha256": "34" * 32,
            "cohort": "/etc/potbot/home/cohort.json",
            "cohort_sha256": "56" * 32,
        },
        context,
    )
    record = {
        "installation_id": settings.value["installation_id"],
        "state": "ready",
        "controller": module._controller_receipt(settings.value["controller_sha256"]),
    }
    commands, calls, native = [], [], []

    def profile(actor):
        value = {
            "workspace_id": str(actor.workspace_id),
            "principal_id": str(actor.principal_id),
            "node_id": str(uuid4()),
            "broker_socket": "/run/fixture/route.sock",
        }
        return NativeRemoteProfile(
            value, hashlib.sha256(canonical_json(value).encode()).hexdigest()
        )

    own, other, second = (
        profile(context),
        profile(WorkspaceContext(uuid4(), uuid4())),
        profile(context),
    )
    monkeypatch.setattr(module, "read_cohort", lambda path, pin: (own, other, second))

    class Route:
        def __init__(self, selected):
            assert selected.bridge is None
            self.profile = selected

        def _request(self, operation, params):
            native.append((self.profile.value["node_id"], operation, params))
            return {"fixture": True}

    monkeypatch.setattr(module, "NativeRouteProxy", Route)
    monkeypatch.setattr(
        module, "windows_environment", lambda: {"SystemRoot": "fixture", "PATH": "fixture"}
    )

    monkeypatch.setattr(module, "run_host", lambda argv, timeout: module.DISTRO + "\n")

    class Manager:
        wsl = "fixture-wsl"

        def _read_receipt(self):
            return record

        def command(self, executable, arguments):
            commands.append((executable, arguments))
            return ["fixture-wsl", executable, *arguments]

    def run(command, **options):
        calls.append((command, options))
        packet = json.loads(options["input"])
        response = module.native_request(
            packet, Path(settings.value["cohort"]), settings.value["cohort_sha256"]
        )
        return subprocess.CompletedProcess(command, 0, canonical_json(response).encode(), b"")

    monkeypatch.setattr(module.subprocess, "run", run)
    client = module.WindowsNativeApiBridge(context, settings, Manager())
    return SimpleNamespace(
        client=client,
        context=context,
        settings=settings,
        record=record,
        own=own,
        other=other,
        second=second,
        commands=commands,
        calls=calls,
        native=native,
    )


def test_windows_home_profiles_remain_scoped_and_reuse_the_sole_native_broker(bridge, monkeypatch):
    monkeypatch.setattr(
        remote_broker,
        "native_client",
        lambda _: pytest.fail("Windows must not open native custody"),
    )
    profiles = bridge.client.profiles()
    assert [item.value["node_id"] for item in profiles] == [
        bridge.own.value["node_id"],
        bridge.second.value["node_id"],
    ]
    selected = bridge.client.profile(bridge.own.value["node_id"])
    assert selected.sha256 == bridge.own.sha256 and selected.bridge is bridge.client
    assert remote_broker.NativeRouteProxy(selected).call("apps.list", {}).result == {
        "fixture": True
    }
    assert bridge.native == [
        (selected.value["node_id"], "call", {"method": "apps.list", "params": {}})
    ]
    command, options = bridge.calls[-1]
    assert command[2:6] == ["-I", "-B", "-m", "potbot.syn_release.remote_api_bridge"]
    assert "root" not in command and "--shell" not in command
    assert options["env"] == {"SystemRoot": "fixture", "PATH": "fixture"}
    assert options["timeout"] == 25 and options["check"] is False
    assert set(json.loads(options["input"])) == {
        "schema",
        "nonce",
        "workspace_id",
        "principal_id",
        "message",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"state": "pending"},
        {"installation_id": "99" * 16},
        {"controller": {}},
        {"pending_controller_sha256": "78" * 32},
        {"setup_phase": "storage-migration"},
        {"restart_required": True},
    ],
)
def test_changed_native_installation_is_refused_before_dispatch(bridge, change):
    bridge.record.update(change)
    with pytest.raises(ScopeDeniedError):
        bridge.client.profiles()
    assert bridge.commands == bridge.calls == bridge.native == []


@pytest.mark.parametrize(
    "change",
    [
        {"workspace_id": str(uuid4())},
        {"principal_id": str(uuid4())},
        {"cohort": "relative/cohort"},
        {"cohort": "/etc/../private/cohort"},
        {"cohort": "/etc/cohort;command"},
        {"installation_id": "invalid"},
        {"controller_sha256": "unreviewed"},
        {"cohort_sha256": "invalid"},
        {"unexpected": "value"},
    ],
)
def test_bridge_configuration_is_closed_scoped_and_cannot_supply_shell_arguments(bridge, change):
    with pytest.raises((ScopeDeniedError, InvalidInputError)):
        module.BridgeSettings.parse({**bridge.settings.value, **change}, bridge.context)


def test_unknown_reply_is_never_replayed_and_contains_no_private_diagnostic(bridge, monkeypatch):
    selected = bridge.client.profile(bridge.own.value["node_id"])
    called = []

    def timeout(command, **options):
        called.append(command)
        raise subprocess.TimeoutExpired(command, 25, output=b"PRIVATE", stderr=b"PRIVATE")

    monkeypatch.setattr(module.subprocess, "run", timeout)
    with pytest.raises(IndeterminateExecutionError) as error:
        bridge.client.request(selected, "call", {"method": "apps.start", "params": {}})
    assert len(called) == 1 and "PRIVATE" not in str(error.value)
    with pytest.raises(CapabilityUnavailableError):
        bridge.client.profiles()
    assert len(called) == 2


@pytest.mark.parametrize("fault", ["nonce", "shape", "duplicate", "oversized", "exit"])
def test_malformed_native_acknowledgement_retains_uncertainty(bridge, monkeypatch, fault):
    selected = bridge.client.profile(bridge.own.value["node_id"])
    calls = []

    def run(command, **options):
        calls.append(command)
        nonce = json.loads(options["input"])["nonce"]
        reply = {"schema": module.RESPONSE, "nonce": nonce, "ok": True, "value": {}, "error": None}
        if fault == "nonce":
            reply["nonce"] = "00" * 32
        if fault == "shape":
            reply["unexpected"] = "value"
        raw = canonical_json(reply).encode()
        if fault == "duplicate":
            raw = raw[:-1] + b',"ok":true}'
        if fault == "oversized":
            raw = b"x" * (module.LIMIT + 1)
        return subprocess.CompletedProcess(command, int(fault == "exit"), raw, b"")

    monkeypatch.setattr(module.subprocess, "run", run)
    with pytest.raises(IndeterminateExecutionError):
        bridge.client.request(selected, "call", {})
    assert len(calls) == 1


def test_profile_change_foreign_node_and_operation_cannot_reach_native_receiver(bridge):
    selected = bridge.client.profile(bridge.own.value["node_id"])
    with pytest.raises(ScopeDeniedError):
        bridge.client.profile(bridge.other.value["node_id"])
    with pytest.raises(ScopeDeniedError):
        bridge.client.request(replace(selected, sha256="99" * 32), "call", {})
    with pytest.raises(ScopeDeniedError):
        bridge.client.request(selected, "shell", {})
    with pytest.raises(ScopeDeniedError):
        bridge.client.request(replace(selected, bridge=None), "call", {})
    assert bridge.native == []


def test_changed_or_duplicate_root_cohort_is_refused_before_profiles_are_read(monkeypatch):
    raw = canonical_json(
        {"profile": "potbot.remote-cog-cohort/1", "profiles": ["/etc/a.json"]}
    ).encode()
    monkeypatch.setattr(native_remote_profile, "protected_bytes", lambda _: raw)
    reads = []
    monkeypatch.setattr(NativeRemoteProfile, "read", lambda path: reads.append(path))
    with pytest.raises(ScopeDeniedError):
        native_remote_profile.read_cohort(Path("/etc/cohort.json"), "99" * 32)
    assert reads == []
    raw = canonical_json(
        {"profile": "potbot.remote-cog-cohort/1", "profiles": ["/etc/a.json", "/etc/a.json"]}
    ).encode()
    with pytest.raises(ScopeDeniedError):
        native_remote_profile.read_cohort(Path("/etc/cohort.json"))
    assert reads == []


def test_direct_and_managed_api_profiles_cannot_be_combined(monkeypatch):
    monkeypatch.setenv("POTBOT_REMOTE_COG_CONFIG", "/etc/cohort.json")
    monkeypatch.setenv("POTBOT_REMOTE_API_BRIDGE", "bridge.json")
    with pytest.raises(ScopeDeniedError, match="ambiguous"):
        remote_applications.installed_profile(WorkspaceContext(uuid4(), uuid4()), str(uuid4()))


def test_remote_posix_recipe_metadata_can_be_observed_without_local_execution():
    operation = NativeOperation(
        "12" * 32,
        "34" * 32,
        "56" * 32,
        "tool.execute",
        ("/opt/potbot/bin/tool",),
        "78" * 32,
        30,
        32 * 1024**2,
        100,
    )
    assert operation.argv == ("/opt/potbot/bin/tool",)


def test_service_accepts_only_an_explicit_windows_bridge_setting(monkeypatch, tmp_path):
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        remote_api_bridge_config=str(tmp_path / "bridge.json"),
    )
    monkeypatch.setattr(service.sys, "platform", "linux")
    with pytest.raises(InvalidInputError):
        config.validate()
    monkeypatch.setattr(service.sys, "platform", "win32")
    config.validate()
    with pytest.raises(InvalidInputError):
        replace(config, remote_api_bridge_config="relative").validate()


def test_service_passes_reviewed_bridge_only_to_api_and_job_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "service_home", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda: "default")
    monkeypatch.setenv("POTBOT_REMOTE_API_BRIDGE", "unreviewed-inherited-path")
    stopped = threading.Event()
    seen = []

    def popen(command, **options):
        seen.append((command[3], options["env"]))
        if len(seen) == 3:
            stopped.set()
        return SimpleNamespace(
            pid=len(seen), poll=lambda: None, stdout=(), terminate=lambda: None, wait=lambda **_: 0
        )

    monkeypatch.setattr(service.subprocess, "Popen", popen)
    selected = str(tmp_path / "bridge.json")
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        remote_api_bridge_config=selected,
    )
    assert (
        service._supervise_owned(config, SimpleNamespace(stopped=stopped, check_stop=lambda: None))
        == 0
    )
    assert [name for name, _ in seen] == ["serve", "jobs", "atomic-graphs"]
    assert [env.get("POTBOT_REMOTE_API_BRIDGE") for _, env in seen] == [selected, selected, None]


def test_stopped_wsl_host_is_observed_without_starting_it(bridge, monkeypatch):
    observed = []

    def running(argv, *, timeout):
        observed.append((argv, timeout))
        return "different-distro\n"

    monkeypatch.setattr(module, "run_host", running)
    with pytest.raises(CapabilityUnavailableError):
        bridge.client.profiles()
    assert observed == [(["fixture-wsl", "--list", "--running", "--quiet"], 5)]
    assert bridge.commands == bridge.calls == bridge.native == []
