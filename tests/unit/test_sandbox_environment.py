"""Host-independent evidence of the exact environment at each dispatch boundary."""

import asyncio
import json
import os
import subprocess
import sys
import zipfile
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.tools import coding_linux, coding_sandbox, scoped_launcher, supervisor
from potbot.tools.interactive_supervisor import InteractiveProcessSupervisor
from potbot.tools.isolation import require_isolated_launch
from potbot.tools.sandbox_environment import (
    guest_defaults,
    launcher_environment,
    windows_launcher_environment,
)
from potbot.tools.secrets import SecretReferenceProvider
from potbot.tools.supervisor import ProcessRequest, ProcessSupervisor
from potbot.workspace_sandbox import WorkspaceSandbox
from tests.fixtures.isolated_process import HOST_ONLY, SENTINEL, poison_host, simulated_launch


def request(root, **kwargs):
    return ProcessRequest((sys.executable, "-V"), root, root, root, **kwargs)


def credential(name):
    return SecretReferenceProvider({"granted": "approved-fake-key"}).resolve(
        {name: "granted"},
        permitted_references=frozenset({"granted"}),
        permitted_environment=frozenset({name}),
    )


def test_real_child_of_sanitized_launcher_does_not_inherit_host(tmp_path, monkeypatch):
    # This checks subprocess environment replacement on the current OS. Real
    # Bubblewrap and descendant qualification lives in the integration suite.
    poison_host(monkeypatch)
    env = windows_launcher_environment() if sys.platform == "win32" else launcher_environment()
    assert not set(HOST_ONLY).intersection(env)
    code = """
import json,os,sys
names=json.loads(sys.argv[1])
print(json.dumps([key for key,value in os.environ.items() if key in names or value==sys.argv[2]]))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, json.dumps(HOST_ONLY), SENTINEL],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert json.loads(result.stdout) == []


def test_process_settings_are_frozen_scoped_and_do_not_accept_parent_copies(tmp_path, monkeypatch):
    values = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "TZ": "UTC", "NO_COLOR": "1"}
    req = request(tmp_path, environment=values)
    values["OPENAI_API_KEY"] = SENTINEL
    assert "OPENAI_API_KEY" not in req.environment
    assert req.environment["HOME"] == str(tmp_path)
    with pytest.raises(TypeError):
        req.environment["HOME"] = str(tmp_path.parent)
    poison_host(monkeypatch)
    with pytest.raises(InvalidInputError):
        request(tmp_path, environment=os.environ.copy())
    for key in (*HOST_ONLY, "PATH", "HOME", "TMPDIR", "XDG_CACHE_HOME", "POTBOT_WORKSPACE_SANDBOX"):
        with pytest.raises(InvalidInputError):
            request(tmp_path, environment={key: str(tmp_path.parent)})
    for key in ("LD_PRELOAD", "PYTHONPATH", "PATH", "BASH_ENV", "POTBOT_DSN", "HOME", "HTTP_PROXY"):
        with pytest.raises(InvalidInputError):
            request(tmp_path, secret_material=credential(key))


@pytest.mark.parametrize("interactive", [False, True])
def test_each_supervisor_spawn_gets_a_new_clean_environment(tmp_path, monkeypatch, interactive):
    class Recorder:
        def prepare(self, *, argv, status_fd, **kwargs):
            return simulated_launch(argv, status_fd, shared=False)

    class StopBeforeSpawn(RuntimeError):
        pass

    calls = []

    def record(*args, **kwargs):
        env = kwargs["env"]
        assert env == {
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C.UTF-8",
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        assert SENTINEL not in repr(args)
        assert not set(HOST_ONLY).intersection(env)
        calls.append(env)
        env["UNRECOGNIZED_HOST_VARIABLE"] = SENTINEL
        raise StopBeforeSpawn

    async def async_record(*args, **kwargs):
        return record(*args, **kwargs)

    loop = asyncio.new_event_loop()
    try:
        monkeypatch.setattr(loop, "subprocess_exec", async_record)
        monkeypatch.setattr(subprocess, "Popen", record)
        poison_host(monkeypatch)
        for _ in range(2):
            req = request(tmp_path)
            if interactive:
                with pytest.raises(StopBeforeSpawn):
                    loop.run_until_complete(InteractiveProcessSupervisor(Recorder()).open(req))
            else:
                result = ProcessSupervisor(Recorder()).run(req)
                assert not result.dispatched
        assert len(calls) == 2 and calls[0] is not calls[1]
    finally:
        loop.close()


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("change", ["remove", "extra", "options", "before", "duplicate"])
def test_missing_or_injected_environment_options_refuse_launch(shared, change):
    command = ("/usr/bin/env", "--", "--clearenv")
    with open(os.devnull, "wb") as status:
        launch = simulated_launch(command, status.fileno(), shared=shared)
        try:
            require_isolated_launch(launch, command, status.fileno(), shared=shared)
            args = list(launch.argv)
            start = args.index("--clearenv")
            if change == "remove":
                del args[start]
            elif change == "duplicate":
                args.insert(start, "--clearenv")
            elif change == "options":
                args[start:start] = ["--args", "99"]
            else:
                index = start if change == "before" else args.index("--chdir")
                args[index:index] = ["--setenv", "GITHUB_TOKEN", SENTINEL]
            with pytest.raises(CapabilityUnavailableError):
                require_isolated_launch(
                    replace(launch, argv=tuple(args)), command, status.fileno(), shared=shared
                )
        finally:
            os.close(launch.pass_fds[0])


def test_authorized_secret_uses_only_private_guest_options(tmp_path, monkeypatch):
    material = credential("BUILD_KEY")
    req = request(tmp_path, environment={"TZ": "UTC"}, secret_material=material)
    poison_host(monkeypatch)

    def record(values):
        assert values == {"TZ": "UTC", "BUILD_KEY": "approved-fake-key"}
        return os.open(os.devnull, os.O_RDONLY)

    monkeypatch.setattr(supervisor, "environment_fd", record)
    with open(os.devnull, "wb") as status:
        launch = simulated_launch(req.argv, status.fileno(), shared=False)
        try:
            prepared = req.prepare_environment(launch, status.fileno(), shared=False)
            try:
                assert prepared.argv.index("--args") > prepared.argv.index("--clearenv")
                assert prepared.argv[prepared.argv.index("--args") + 1] == str(
                    prepared.pass_fds[-1]
                )
                assert "approved-fake-key" not in repr((prepared, req))
                assert SENTINEL not in repr(prepared)
            finally:
                os.close(prepared.pass_fds[-1])
        finally:
            os.close(launch.pass_fds[0])


def test_shared_worker_trusts_only_its_profile(tmp_path, monkeypatch):
    poison_host(monkeypatch)
    req = request(tmp_path, environment={"TZ": "UTC"})
    with open(os.devnull, "wb") as status:
        launch = simulated_launch(req.argv, status.fileno(), shared=True)
        try:
            assert req.prepare_environment(launch, status.fileno(), shared=True) == launch
            assert "UTC" not in launch.argv
            assert SENTINEL not in repr(launch)
            with pytest.raises(CapabilityUnavailableError):
                request(tmp_path, secret_material=credential("BUILD_KEY")).prepare_environment(
                    launch, status.fileno(), shared=True
                )
        finally:
            os.close(launch.pass_fds[0])


def test_nested_fixture_and_shared_git_commands_also_start_clean(tmp_path, monkeypatch):
    from potbot.evaluation import repository_fixture
    from potbot.tools import shared_tool_store

    calls = []

    def record(argv, **kwargs):
        env = kwargs["env"]
        assert SENTINEL not in env.values()
        assert not set(HOST_ONLY).intersection(env) - {"GIT_CONFIG_GLOBAL"}
        if "GIT_CONFIG_GLOBAL" in env:
            assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        calls.append(env)
        return subprocess.CompletedProcess(argv, 0, "" if kwargs.get("text") else b"")

    monkeypatch.setattr(subprocess, "run", record)
    monkeypatch.setattr(repository_fixture, "_validate", lambda value: value)
    monkeypatch.setattr(shared_tool_store, "validate_git_metadata", lambda root: None)
    poison_host(monkeypatch)
    repository_fixture._git(tmp_path, "status")
    repository_fixture.check_repository_fixture(SimpleNamespace(path=tmp_path))
    shared_tool_store.SharedToolStore._git(SimpleNamespace(git="/usr/bin/git"), tmp_path, "status")
    assert len({id(env) for env in calls}) == 3


def test_scoped_worker_rejects_an_environment_in_its_protocol():
    spec = {"argv": [sys.executable], "targets": [5]}
    assert scoped_launcher._validate_worker(spec, [0, 1, 2, 3]) == [5]
    with pytest.raises(CapabilityUnavailableError):
        scoped_launcher._validate_worker({**spec, "env": {"PATH": SENTINEL}}, [0, 1, 2, 3])


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_coding_transport_clears_host_and_packages_policy(tmp_path, monkeypatch, platform):
    work = WorkspaceSandbox(tmp_path)
    repo = work.path("repository") / "demo"
    repo.mkdir(parents=True)
    work.path("tmp").mkdir()
    win_env = {
        "SystemRoot": str(tmp_path),
        "WINDIR": str(tmp_path),
        "PATH": str(tmp_path / "System32"),
    }
    monkeypatch.setattr(coding_sandbox, "windows_launcher_environment", lambda: win_env)
    monkeypatch.setattr(
        coding_sandbox, "sys", SimpleNamespace(platform=platform, executable="/usr/bin/python3")
    )
    monkeypatch.setattr(
        coding_sandbox.tempfile, "TemporaryDirectory", lambda *, dir: nullcontext(dir)
    )
    worker = coding_sandbox.CodingSandbox(lambda: work, "demo", "potbot-test")

    def record(argv, **kwargs):
        assert kwargs["cwd"] == work.root
        assert kwargs["env"] == (win_env if platform == "win32" else launcher_environment())
        assert SENTINEL not in repr((argv, kwargs))
        if platform == "win32":
            assert argv[argv.index("--exec") + 1 : argv.index("-IB")][:2] == ["/usr/bin/env", "-i"]
            assert "WSLENV" not in kwargs["env"]
        with zipfile.ZipFile(work.path("tmp") / "worker.pyz") as archive:
            assert "potbot/tools/sandbox_environment.py" in archive.namelist()
        return subprocess.CompletedProcess(argv, 0, b'{"exit":0,"output":"","isolation":"fixture"}')

    monkeypatch.setattr(subprocess, "run", record)
    poison_host(monkeypatch)
    assert worker._call(repo, "inspect", {}) == (0, b"", "fixture")


def test_coding_worker_inner_launch_starts_clean(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "repository" / "demo").mkdir(parents=True)

    def prepare(*, argv, status_fd, **kwargs):
        return simulated_launch(argv, status_fd, shared=False)

    monkeypatch.setattr(coding_linux, "BubblewrapBackend", lambda: SimpleNamespace(prepare=prepare))
    monkeypatch.setattr(
        os,
        "memfd_create",
        lambda name: os.open(tmp_path / name, os.O_RDWR | os.O_CREAT | os.O_EXCL),
        raising=False,
    )

    def record(argv, **kwargs):
        assert kwargs["env"] == launcher_environment()
        assert "--clearenv" in argv
        assert SENTINEL not in repr((argv, kwargs["env"]))
        raise CapabilityUnavailableError("stopped before spawn")

    monkeypatch.setattr(subprocess, "Popen", record)
    poison_host(monkeypatch)
    with pytest.raises(CapabilityUnavailableError, match="stopped before spawn"):
        coding_linux.launch(
            tmp_path / "archive",
            {"operation": "inspect", "area": "repository", "directory": "demo", "input": {}},
        )


def test_default_guest_environment_replaces_host_home_and_paths(monkeypatch):
    poison_host(monkeypatch)
    options = guest_defaults()
    assert options[0] == "--clearenv"
    values = dict(zip(options[2::3], options[3::3], strict=True))
    assert not set(HOST_ONLY).intersection(values)
    assert all(values[key] == "/tmp" for key in ("HOME", "TMPDIR", "TMP", "TEMP"))
    assert values["PATH"] == "/usr/bin:/bin"
    assert SENTINEL not in repr(values)
