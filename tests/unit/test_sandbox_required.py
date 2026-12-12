"""Admission checks before any native or local job reaches a process launcher."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.tools import controlled_remote as remote
from potbot.tools.native_workspace_executor import SystemdNativeExecutor
from potbot.tools.supervisor import ProcessRequest


def test_local_argv_cannot_supply_its_own_workspace(tmp_path):
    work = tmp_path / "candidate"
    work.mkdir()
    command = (sys.executable, "-V")
    with pytest.raises(TypeError):
        ProcessRequest(argv=command, cwd=work, workspace_root=work)
    for bad in (None, Path(work.anchor), Path("relative"), tmp_path / "elsewhere"):
        with pytest.raises(InvalidInputError):
            ProcessRequest(command, work, work, bad)
    with pytest.raises(InvalidInputError):
        ProcessRequest(command, tmp_path, work, tmp_path)


def test_native_executor_cannot_run_a_host_command_or_claim_a_grant(monkeypatch):
    executor = object.__new__(SystemdNativeExecutor)

    def denied(*args):
        raise ScopeDeniedError("unprovisioned")

    executor.control = SimpleNamespace(require=denied)
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: pytest.fail("host process attempted"))
    with pytest.raises(ScopeDeniedError, match="unprovisioned"):
        executor._operation({"permission": "model.invoke"})
    with pytest.raises(ScopeDeniedError, match="unprovisioned"):
        executor.command(["/usr/bin/systemd-run", "--quiet"])
    with pytest.raises(ScopeDeniedError):
        executor.command(["/bin/echo", "test"])


@pytest.fixture
def enrolled(monkeypatch, tmp_path):
    # Exercise production comparisons with synthetic Linux files. Never starts a unit.
    import potbot.tools as tools
    from potbot.domain.serialization import content_hash

    def new():
        return str(uuid4())

    path = tmp_path / "runner"
    node, workspace, attempt, boot = new(), new(), new(), new()
    target = {
        "profile": "potbot.native-remote-target/1",
        "node_id": node,
        "workspace_id": workspace,
        "source_node_id": new(),
        "source_workspace_id": new(),
        "environment_sha256": "a" * 64,
        "executor": {"project_root": str(tmp_path / "project")},
    }
    scope = {
        "sourceWorkspaceId": target["source_workspace_id"],
        "targetWorkspaceId": workspace,
        "sourceNodeId": target["source_node_id"],
        "targetNodeId": node,
    }
    state = {"phase": "prepared", "attemptId": attempt, "bootId": boot, "manifestSha256": "b" * 64}
    service = {
        "node_id": node,
        "workspace_id": workspace,
        "environment_sha256": target["environment_sha256"],
        "manifest_sha256": state["manifestSha256"],
        "runner_profile": str(path),
        "prepare_receipt_sha256": content_hash(state),
    }
    files = {path: remote.services.canonical(target), Path("/etc/machine-id"): b"assigned-host\n"}
    files[remote.ASSIGNMENT] = remote.services.canonical(
        {
            "profile": "potbot.fully-controlled-remote-workspace/1",
            "attempt_id": attempt,
            "node_id": node,
            "workspace_id": workspace,
            "runner_sha256": hashlib.sha256(files[path]).hexdigest(),
            "services_sha256": "c" * 64,
            "machine_id_sha256": hashlib.sha256(files[Path("/etc/machine-id")]).hexdigest(),
        }
    )

    def checked_service(source, pin):
        assert source == remote.services.ROOT / (node + ".json") and pin == "c" * 64
        return service

    checked = []

    def checkpoint(source):
        assert source == tmp_path / node / (attempt + ".json")
        return state

    prepare = SimpleNamespace(
        JOURNAL=tmp_path,
        directory=lambda *a, **kw: None,
        private_read=checkpoint,
        sha=content_hash,
        result_receipt=lambda row: row,
        verify_resources=lambda *args: checked.append(args),
    )
    monkeypatch.setattr(tools, "remote_prepare_program", prepare, raising=False)
    monkeypatch.setattr(remote, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(remote.services, "protected", lambda p, **kw: files[p])
    monkeypatch.setattr(remote.services, "load", checked_service)
    read = Path.read_text

    def read_boot(self, *a, **kw):
        return boot if self == Path("/proc/sys/kernel/random/boot_id") else read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", read_boot)
    control = remote.ControlledRemote.from_target(path, files[path])
    control.require(scope)
    assert len(checked) == 2 and checked[0] == (state, tmp_path / "project", node, workspace)
    return control, scope, state, files, service


@pytest.mark.parametrize(
    "change",
    [
        "removed",
        "host",
        "runner",
        "receipt",
        "manifest",
        "phase",
        "boot",
        "wrong_owner",
        "grant_only",
        "environment",
        "node",
        "assignment",
    ],
)
def test_remote_proof_is_rechecked_at_admission(enrolled, change):
    control, scope, state, files, service = enrolled
    if change == "removed":
        files.pop(remote.ASSIGNMENT)
    elif change == "host":
        files[Path("/etc/machine-id")] = b"another host"
    elif change == "runner":
        files[control.profile] += b" "
    elif change == "receipt":
        service["prepare_receipt_sha256"] = "0" * 64
    elif change == "manifest":
        service["manifest_sha256"] = "0" * 64
    elif change == "phase":
        state["phase"] = "accepted"
    elif change == "boot":
        from potbot.domain.serialization import content_hash

        state["bootId"] = str(uuid4())
        service["prepare_receipt_sha256"] = content_hash(state)
    elif change == "wrong_owner":
        scope["sourceWorkspaceId"] = str(uuid4())
    elif change == "grant_only":
        scope = {"grantId": str(uuid4()), "targetWorkspaceId": control.workspace}
    elif change == "environment":
        service["environment_sha256"] = "d" * 64
    elif change == "node":
        scope["targetNodeId"] = str(uuid4())
    else:
        files[remote.ASSIGNMENT] = remote.services.canonical({"fullyControlled": True})
    with pytest.raises(ScopeDeniedError):
        control.require(scope)


@pytest.mark.parametrize("field", ["node_id", "workspace_id"])
def test_local_host_cannot_be_its_own_remote(enrolled, field):
    control, _, _, files, _ = enrolled
    target = json.loads(files[control.profile])
    target["source_" + field] = target[field]
    with pytest.raises(ScopeDeniedError, match="distinct"):
        remote.ControlledRemote.from_target(control.profile, remote.services.canonical(target))


def test_direct_process_substitution_cannot_reach_any_launcher(tmp_path, monkeypatch):
    import asyncio

    from potbot.domain.errors import CapabilityUnavailableError
    from potbot.tools.interactive_supervisor import InteractiveProcessSupervisor
    from potbot.tools.isolation import IsolationLaunch
    from potbot.tools.supervisor import ProcessSupervisor

    class MissingIsolation:
        def prepare(self, *, argv, status_fd, **options):
            return IsolationLaunch(argv, (status_fd,), "a" * 64)

    def disallow(*args, **kwargs):
        pytest.fail("unconfined process creation attempted")

    monkeypatch.setattr("subprocess.Popen", disallow)
    monkeypatch.setattr(asyncio.BaseEventLoop, "subprocess_exec", disallow)
    request = ProcessRequest((sys.executable, "-V"), tmp_path, tmp_path, tmp_path)
    result = ProcessSupervisor(MissingIsolation()).run(request)
    assert not result.dispatched and result.error_code == "capability_unavailable"
    with pytest.raises(CapabilityUnavailableError, match="sandbox"):
        asyncio.run(InteractiveProcessSupervisor(MissingIsolation()).open(request))


@pytest.mark.parametrize(
    "changed", ["launcher", "network", "seccomp", "status", "command", "capabilities"]
)
def test_changed_sandbox_envelope_refused_before_spawn(changed):
    import os
    from dataclasses import replace

    from potbot.domain.errors import CapabilityUnavailableError
    from potbot.tools.isolation import require_isolated_launch
    from tests.fixtures.isolated_process import simulated_launch

    command = ("/usr/bin/python3", "-V")
    with open(os.devnull, "wb") as status:
        launch = simulated_launch(command, status.fileno(), shared=False)
        try:
            require_isolated_launch(launch, command, status.fileno())
            args = list(launch.argv)
            index = {
                "launcher": 6,
                "network": 7,
                "seccomp": -6,
                "status": -4,
                "command": -1,
                "capabilities": 11,
            }
            args[index[changed]] = "changed"
            with pytest.raises(CapabilityUnavailableError):
                require_isolated_launch(replace(launch, argv=tuple(args)), command, status.fileno())
        finally:
            os.close(launch.pass_fds[0])
