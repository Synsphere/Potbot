from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from potbot.dependencies import project_root
from potbot.domain.errors import StateMismatchError
from potbot.windows_core_runtime import (
    _MAX_PROCESS_LOG_BYTES,
    _ROOT_BOOTSTRAP,
    _SANDBOX_IMAGE_INPUTS,
    _SOURCE_TOP,
    WSL_KERNEL_ARCHIVE_SHA256,
    WSL_KERNEL_MANIFEST_SHA256,
    WSL_KERNEL_PUBLIC_KEY,
    WSL_KERNEL_RELEASE,
    WSL_KERNEL_TAG,
    _failed_bootstrap_stage,
    _failed_qualification_stage,
    _runtime_secret_environment,
    _sandbox_image_source,
    _stream_process,
    _supervisor_command,
    _write_process_log,
    _wsl_environment,
)


@pytest.mark.parametrize(
    "names,running", [("Ubuntu\n", False), ("\ufeffPOTBOT-SynOperator\r\n", True)]
)
def test_cold_stop_observation_checks_owned_registration_before_and_after(
    monkeypatch, names, running
):
    from types import SimpleNamespace

    from potbot import windows_core_runtime as core
    from potbot.syn_release import host

    receipt = {"state": "ready", "registration_id": "owned"}
    registration = host.WslRegistration("owned", Path("owned"), 2)
    calls = []

    def verify(selected, record):
        calls.append((selected, record))
        assert record == receipt
        return selected

    manager = SimpleNamespace(
        wsl="wsl.exe", _read_receipt=lambda: dict(receipt), _require_registration=verify
    )
    monkeypatch.setattr(host, "_registered_distro", lambda: registration)

    def check_status(argv, *, timeout):
        assert calls == [(registration, receipt)]
        assert timeout == 15
        if argv == ["wsl.exe", "--list", "--quiet"]:
            return "Ubuntu\nPotbot-SynOperator\n"
        assert argv == ["wsl.exe", "--list", "--running", "--quiet"]
        return names

    monkeypatch.setattr(host, "run_host", check_status)
    assert core._owned_distribution_running(manager) is running
    assert calls == [(registration, receipt)] * 2


def test_unrecognized_wsl_status_does_not_confirm_stop(monkeypatch):
    from types import SimpleNamespace

    from potbot import windows_core_runtime as core
    from potbot.domain.errors import CapabilityUnavailableError
    from potbot.syn_release import host

    manager = SimpleNamespace(
        wsl="wsl.exe",
        _read_receipt=lambda: {"state": "ready", "registration_id": "owned"},
        _require_registration=lambda selected, _record: selected,
    )
    monkeypatch.setattr(host, "_registered_distro", lambda: "owned")
    monkeypatch.setattr(
        host,
        "run_host",
        lambda argv, **_kw: (
            "Potbot-SynOperator\n" if argv[2] == "--quiet" else "Unexpected status text\n"
        ),
    )
    with pytest.raises(CapabilityUnavailableError, match="Cannot verify"):
        core._owned_distribution_running(manager)


def test_windows_core_runtime_forwards_only_scoped_runtime_secrets(monkeypatch) -> None:
    from potbot.syn_release import host

    monkeypatch.setenv("POTBOT_ADMIN_DSN", "must-not-reach-core-runtime")
    monkeypatch.setattr(
        host,
        "windows_environment",
        lambda: {"SystemRoot": r"C:\\Windows", "PATH": r"C:\\Windows\\System32"},
    )
    token = "x" * 48
    application_dsn = "postgresql://restricted:secret@127.0.0.1:55436/potbot"
    supervisor = _runtime_secret_environment(token, application_dsn)
    assert supervisor["POTBOT_XPRA_BRIDGE_TOKEN"] == token
    assert supervisor["POTBOT_DSN"] == application_dsn
    assert supervisor["POTBOT_NON_INTERACTIVE"] == "1"
    assert "POTBOT_ADMIN_DSN" not in supervisor

    custody = {
        **supervisor,
        "SYN_HOST_CUSTODY_PIPE": "SynHostCustody-" + "a" * 32,
        "SYN_HOST_CUSTODY_CLIENT_WIN": "/usr/local/libexec/potbot-parent-keystore-client",
        "SYN_HOST_CUSTODY_POWERSHELL": "/usr/local/libexec/potbot-parent-keystore-client",
        "POTBOT_PARENT_KEYSTORE_HOST": "172.30.16.1",
        "POTBOT_PARENT_KEYSTORE_PORT": "42319",
        "POTBOT_PARENT_KEYSTORE_SESSION": "SynHostCustody-" + "a" * 32,
        "POTBOT_PARENT_KEYSTORE_TOKEN": "11" * 32,
        "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED": "1",
        "WSLENV": (
            "SYN_HOST_CUSTODY_PIPE/u:"
            "SYN_HOST_CUSTODY_CLIENT_WIN/u:"
            "SYN_HOST_CUSTODY_POWERSHELL/pu:"
            "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED/u"
        ),
    }
    result = _wsl_environment(custody, token, application_dsn)
    forwarded = result["WSLENV"].split(":")
    assert "POTBOT_XPRA_BRIDGE_TOKEN/u" in forwarded
    assert "POTBOT_DSN/u" in forwarded
    assert "POTBOT_NON_INTERACTIVE/u" in forwarded
    assert "POTBOT_PARENT_KEYSTORE_TOKEN/u" in forwarded
    assert "SYN_HOST_CUSTODY_POWERSHELL/pu" not in forwarded
    assert result["SYN_HOST_CUSTODY_POWERSHELL"] == custody["SYN_HOST_CUSTODY_POWERSHELL"]
    assert "POTBOT_ADMIN_DSN" not in result["WSLENV"]
    assert "DBUS_SESSION_BUS_ADDRESS" not in result
    assert set(result) <= {
        "SystemRoot",
        "PATH",
        "SYN_HOST_CUSTODY_PIPE",
        "SYN_HOST_CUSTODY_CLIENT_WIN",
        "SYN_HOST_CUSTODY_POWERSHELL",
        "POTBOT_PARENT_KEYSTORE_HOST",
        "POTBOT_PARENT_KEYSTORE_PORT",
        "POTBOT_PARENT_KEYSTORE_SESSION",
        "POTBOT_PARENT_KEYSTORE_TOKEN",
        "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED",
        "POTBOT_XPRA_BRIDGE_TOKEN",
        "POTBOT_DSN",
        "POTBOT_NON_INTERACTIVE",
        "WSLENV",
    }


@pytest.mark.parametrize("token", ["short", "x\n" * 20])
def test_windows_core_runtime_rejects_bad_bridge_tokens(monkeypatch, token: str) -> None:
    from potbot.syn_release import host

    monkeypatch.setattr(host, "windows_environment", lambda: {"SystemRoot": r"C:\\Windows"})
    with pytest.raises(StateMismatchError):
        _runtime_secret_environment(token, "postgresql://restricted@127.0.0.1/potbot")


def test_windows_core_runtime_uses_host_custody_supervisor() -> None:
    command = _supervisor_command(
        "/var/lib/potbot/core-source/" + "a" * 64 + "/.venv/bin/python",
        "/home/synoperator/.local/share/potbot/core/workspace/private/core-state.json",
    )
    assert command[:6] == (
        __import__("sys").executable,
        "-I",
        "-B",
        "-m",
        "potbot.windows_core_runtime",
        "supervise",
    )
    source = (project_root() / "src/potbot/windows_core_runtime.py").read_text(encoding="utf-8")
    assert "with windows_host_custody(manager) as custody_environment:" in source
    assert 'resolve_postgres_dsn("application")' in source
    assert '"POTBOT_NON_INTERACTIVE": "1"' in source


def test_root_bootstrap_enables_universe_and_marks_failure_stages() -> None:
    assert "add-apt-repository --yes universe" in _ROOT_BOOTSTRAP
    for stage in (
        "ubuntu-repositories",
        "core-packages",
        "uv",
        "cosign",
        "source-staging",
        "locked-python",
        "service-runtime-permissions",
        "service-venv-permissions",
        "service-runtime-probe",
    ):
        assert f'progress "{stage}"' in _ROOT_BOOTSTRAP
    assert "POTBOT_BOOTSTRAP_FAILED_STAGE=%s" in _ROOT_BOOTSTRAP
    assert "install -d -m 0755 -o root -g root /var/lib/potbot" in _ROOT_BOOTSTRAP
    assert "/usr/bin/python3.12 -m venv --copies" in _ROOT_BOOTSTRAP
    assert 'test ! -L "$UV_PROJECT_ENVIRONMENT/bin/python"' in _ROOT_BOOTSTRAP
    assert '--python "$UV_PROJECT_ENVIRONMENT/bin/python"' in _ROOT_BOOTSTRAP
    assert "--no-editable" in _ROOT_BOOTSTRAP
    assert "--link-mode copy" in _ROOT_BOOTSTRAP
    assert 'chgrp -hR "$service_gid" "$UV_PROJECT_ENVIRONMENT"' in _ROOT_BOOTSTRAP
    assert 'chmod -R u+rwX,g+rX,g-w,o-rwx "$UV_PROJECT_ENVIRONMENT"' in _ROOT_BOOTSTRAP
    assert 'service_gid="$(id -g synoperator)"' in _ROOT_BOOTSTRAP
    assert '-path "$UV_PROJECT_ENVIRONMENT" -prune' in _ROOT_BOOTSTRAP
    assert "chmod u+rwX,g+rX,g-w,o-rwx" in _ROOT_BOOTSTRAP
    assert "chmod g+s" in _ROOT_BOOTSTRAP
    assert (
        'install -d -m 2750 -o root -g "$service_gid" "$UV_PROJECT_ENVIRONMENT"' in _ROOT_BOOTSTRAP
    )
    assert "umask 0027" in _ROOT_BOOTSTRAP
    assert "/usr/sbin/runuser -u synoperator --" in _ROOT_BOOTSTRAP
    assert "import potbot.tools.scoped_provision" in _ROOT_BOOTSTRAP
    assert "import potbot.tools.scoped_launcher" in _ROOT_BOOTSTRAP


def test_wsl_source_bundle_covers_all_wheel_force_includes() -> None:
    root = project_root()
    document = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    forced = document["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    staged = tuple(Path(item) for item in _SOURCE_TOP)

    missing = [
        source
        for source in forced
        if not any(
            Path(source) == candidate or candidate in Path(source).parents for candidate in staged
        )
    ]
    assert missing == []


def test_failed_bootstrap_stage_uses_last_marker() -> None:
    stderr = (
        "apt output\nPOTBOT_BOOTSTRAP_FAILED_STAGE=ubuntu-repositories\n"
        "retry output\nPOTBOT_BOOTSTRAP_FAILED_STAGE=core-packages\n"
    )
    assert _failed_bootstrap_stage(stderr) == "core-packages"
    assert _failed_bootstrap_stage("ordinary error") == "unknown"


def test_process_log_is_bounded_and_retained_under_service_home(tmp_path) -> None:
    result = subprocess.CompletedProcess(
        ["fixture"], 17, stdout="o" * _MAX_PROCESS_LOG_BYTES, stderr="e" * _MAX_PROCESS_LOG_BYTES
    )
    path = _write_process_log(tmp_path, "wsl-core-bootstrap.log", result)
    payload = path.read_bytes()
    assert path == tmp_path / ".potbot" / "service" / "wsl-core-bootstrap.log"
    assert len(payload) <= _MAX_PROCESS_LOG_BYTES
    assert payload.startswith(b"[older diagnostic output truncated]\n")
    assert b"e" * 1024 in payload


def test_windows_core_pins_the_signed_taskstats_kernel_release() -> None:
    assert WSL_KERNEL_TAG == "v0.5.0.dev13"
    assert WSL_KERNEL_RELEASE.endswith("-potbot-ns-taskstats")
    assert (
        WSL_KERNEL_ARCHIVE_SHA256
        == "b814f2e50df83aa7fd0c5b7ca7ea8df3fa0b8694bb62ef8b8721033f1788f0c4"
    )
    assert (
        WSL_KERNEL_MANIFEST_SHA256
        == "7da3d6b6bbc778df001f557107c66d377c676a1e1d2410043ac843cebf81554e"
    )
    assert (
        WSL_KERNEL_PUBLIC_KEY == "945786a5587110a061a6b73a02057b327f1ce819db4b0b5850201fbca41149cb"
    )


def test_failed_qualification_stage_uses_last_marker() -> None:
    stderr = (
        "POTBOT_QUALIFICATION_STAGE=scoped-launcher\nPOTBOT_QUALIFICATION_STAGE=sandbox-image\n"
    )
    assert _failed_qualification_stage(stderr) == "sandbox-image"
    assert _failed_qualification_stage("ordinary error") == "unknown"


def test_wsl_qualifier_emits_named_stage_markers() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    for stage in (
        "runtime-preflight",
        "service-identities",
        "scoped-launcher",
        "sandbox-image",
        "workspace-state",
        "finalize",
        "complete",
    ):
        assert f'_qualification_stage("{stage}")' in source
    assert "[Potbot WSL] qualification:" in source


def test_stream_process_forwards_and_retains_output(capsys) -> None:
    result = _stream_process(
        [
            __import__("sys").executable,
            "-c",
            "import sys; print('live-out'); print('live-err', file=sys.stderr)",
        ],
        timeout=10,
        env=dict(os.environ),
    )
    visible = capsys.readouterr()
    assert result.returncode == 0
    assert "live-out" in visible.out
    assert "live-err" in visible.err
    assert "live-out" in result.stdout
    assert "live-err" in result.stderr


def test_stream_process_retains_final_receipt_while_progress_sink_blocks(monkeypatch) -> None:
    import io
    import sys
    import time

    class SlowLog(io.StringIO):
        def flush(self) -> None:
            if self.getvalue() == "progress\n":
                time.sleep(5.25)

    sink = SlowLog()
    with monkeypatch.context() as local:
        local.setattr(sys, "stdout", sink)
        result = _stream_process(
            [
                sys.executable,
                "-c",
                "import sys; print('progress'); print('receipt'); print('complete', file=sys.stderr)",
            ],
            timeout=15,
            env=dict(os.environ),
        )

    assert result.returncode == 0
    assert result.stdout == sink.getvalue() == "progress\nreceipt\n"
    assert result.stderr == "complete\n"


def test_sandbox_image_source_is_git_derived_and_tracks_workflow_triggers() -> None:
    assert ".github/workflows/sandbox-system-image.yml" in _SANDBOX_IMAGE_INPUTS
    assert "sandbox" in _SANDBOX_IMAGE_INPUTS
    assert "src/potbot/tools/queue_transport_worker.py" in _SANDBOX_IMAGE_INPUTS
    assert "tests/unit/test_workspace_qualification_smoke.py" in _SANDBOX_IMAGE_INPUTS

    workflow = (project_root() / ".github/workflows/sandbox-system-image.yml").read_text(
        encoding="utf-8"
    )
    push_block = workflow.split("  pull_request:", 1)[0]
    paths_block = push_block.split("    paths:", 1)[1]
    workflow_paths = {
        line.strip()[2:] for line in paths_block.splitlines() if line.strip().startswith("- ")
    }
    normalized = {item[:-3] if item.endswith("/**") else item for item in workflow_paths}
    assert set(_SANDBOX_IMAGE_INPUTS) == normalized

    value = _sandbox_image_source(project_root())
    assert len(value) == 40
    assert all(character in "0123456789abcdef" for character in value)


def test_sandbox_image_source_uses_the_mainline_merge_commit(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Potbot test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-b", "main")
    image_input = tmp_path / "sandbox" / "Dockerfile"
    image_input.parent.mkdir()
    image_input.write_text("FROM scratch\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Initial published image")
    first_source = git("rev-parse", "HEAD")
    assert _sandbox_image_source(tmp_path) == first_source

    git("checkout", "-b", "image-pr")
    image_input.write_text("FROM scratch\nLABEL test=changed\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Update image input in PR")
    git("checkout", "main")
    git("merge", "--no-ff", "image-pr", "-m", "Merge image PR")
    published_source = git("rev-parse", "HEAD")
    assert _sandbox_image_source(tmp_path) == published_source

    git("commit", "--allow-empty", "-m", "Unrelated main commit")
    assert _sandbox_image_source(tmp_path) == published_source

    worker = tmp_path / "src" / "potbot" / "tools" / "xpra_browser_worker.py"
    worker.parent.mkdir(parents=True)
    worker.write_text('STARTUP_PROTOCOL = "potbot-browser-startup/v1"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "New browser readiness wire protocol")
    assert _sandbox_image_source(tmp_path) == git("rev-parse", "HEAD")
    dockerfile = project_root() / "sandbox" / "image" / "Dockerfile"
    assert (
        "COPY src/potbot/tools/xpra_browser_worker.py /opt/potbot/browser_worker.py"
        in dockerfile.read_text(encoding="utf-8")
    )


def test_wsl_runtime_resolves_synsphere_signed_image_instead_of_hard_coding_digest() -> None:
    root = project_root()
    source = (root / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    workflow = (root / ".github/workflows/sandbox-system-image.yml").read_text(encoding="utf-8")
    assert 'IMAGE = "ghcr.io/synsphere/potbot-sandbox"' in source
    assert "https://github.com/Synsphere/Potbot/" in source
    assert "IMAGE_DIGEST =" not in source
    assert "IMAGE_SOURCE =" not in source
    assert "{variant}-{image_source}-amd64" in source
    assert "src/potbot/tools/queue_transport_worker.py" in workflow


def test_wsl_qualification_passes_installed_scoped_launcher_environment() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    assert '"POTBOT_OPERATOR_SCOPED_LAUNCHER": str(SCOPED_SOCKET)' in source
    assert "monitor_environment = _monitor_environment()" in source
    assert 'line == "# Managed by Potbot scoped launcher v2; do not edit"' in source


def test_wsl_sandbox_qualification_runs_as_complete_synoperator_identity() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    assert "os.chown(qroot, service.pw_uid, service.pw_gid)" in source
    assert '"--reuid",' in source
    assert "str(service.pw_uid)" in source
    assert "service.pw_gid != 69" in source
    assert '"--regid",' in source
    assert "str(service.pw_gid)" in source
    assert '"HOME": service.pw_dir' in source
    assert '"PYTHONNOUSERSITE": "1"' in source
    assert "_verify_image(" in source
    assert "service," in source


def test_wsl_image_cache_wrapper_is_traversable_but_not_writable_by_synoperator() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    assert "def _prepare_image_cache_access(" in source
    assert 'bundle = image_root / "bundle"' in source
    assert "os.chown(directory, 0, service.pw_gid)" in source
    assert "os.chmod(directory, 0o750)" in source
    assert "stat.S_IWGRP | stat.S_IWOTH" in source
    assert "root_info.st_uid != 0" in source
    assert "root_info.st_mode & stat.S_IXOTH" in source
    assert "_prepare_image_cache_access(image_root, rootfs, service)" in source


def test_wsl_root_prepares_qualification_scratch_before_privilege_drop() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    assert '("tools", 69, 0o2775)' in source
    assert '("ai", service.pw_gid, 0o775)' in source
    assert '("private", service.pw_gid, 0o700)' in source
    assert '("audit", service.pw_gid, 0o700)' in source
    assert "os.chown(path, service.pw_uid, gid)" in source
    assert "str(service.pw_uid)" in source
    assert "str(service.pw_gid)" in source


def test_wsl_workspace_shared_tools_are_gid69_setgid() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    assert "(tools, 69, 0o2775)" in source
    assert "_ensure_directory(path, service.pw_uid, gid, mode)" in source
    assert "(home, service.pw_gid, 0o700)" in source
    assert "(models, service.pw_gid, 0o755)" in source


def test_wsl_workspace_ai_config_matches_qualified_group_writable_layout() -> None:
    source = (project_root() / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    # The disposable image qualifier and the persistent workspace must enforce
    # the same writable /etc/ai contract. Keep history operator-private.
    assert "(ai, service.pw_gid, 0o775)" in source
    assert '("ai", service.pw_gid, 0o775)' in source
    assert "(ai, service.pw_gid, 0o700)" not in source
    assert "(past, service.pw_gid, 0o700)" in source


def test_wsl_terminal_recipe_dependency_is_in_sandbox_image() -> None:
    root = project_root()
    source = (root / "src/potbot/wsl_core_runtime.py").read_text(encoding="utf-8")
    image = (root / "sandbox/image/Dockerfile").read_text(encoding="utf-8")
    install = image.split("apt-get install -y --no-install-recommends", 1)[1].split(
        "&& apt-get clean", 1
    )[0]
    assert '"/usr/bin/xterm"' in source
    assert "xterm" in install.split()


@pytest.mark.skipif(os.name != "posix", reason="Linux-only WSL runtime module")
def test_wsl_finalize_refreshes_qualification_without_treating_it_as_image_change(
    tmp_path: Path,
) -> None:
    from uuid import uuid4

    from potbot.wsl_core_runtime import _activate_workspace_image_pin

    workspace = uuid4()
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    digest = "a" * 64
    source = "b" * 40
    first_qualification = "c" * 64
    next_qualification = "d" * 64

    class Ledger:
        def __init__(self) -> None:
            self.pin = None
            self.calls = []

        def image_status(self, selected):
            assert selected == workspace
            return None if self.pin is None else dict(self.pin)

        def pin_image(self, selected, **kwargs):
            assert selected == workspace
            expected = kwargs.pop("expected_revision", 0)
            current = 0 if self.pin is None else self.pin["revision"]
            assert expected == current
            revision = current + 1
            self.pin = {
                **kwargs,
                "rootfs_path": str(kwargs["rootfs_path"]),
                "revision": revision,
            }
            self.calls.append(dict(self.pin))
            return revision

    ledger = Ledger()
    assert (
        _activate_workspace_image_pin(
            ledger,
            workspace,
            image_digest=digest,
            image_source=source,
            rootfs=rootfs,
            qualification=first_qualification,
        )
        == 1
    )
    assert (
        _activate_workspace_image_pin(
            ledger,
            workspace,
            image_digest=digest,
            image_source=source,
            rootfs=rootfs,
            qualification=next_qualification,
        )
        == 2
    )
    assert ledger.pin["qualification_sha256"] == next_qualification
    assert len(ledger.calls) == 2

    next_rootfs = tmp_path / "next-rootfs"
    next_rootfs.mkdir()
    # Even an identical receipt must not hide a changed image binding.
    for expected, receipt in ((3, next_qualification), (4, "f" * 64), (4, "f" * 64)):
        assert (
            _activate_workspace_image_pin(
                ledger,
                workspace,
                image_digest="e" * 64,
                image_source="f" * 40,
                rootfs=next_rootfs,
                qualification=receipt,
            )
            == expected
        )
    assert ledger.pin["digest"] == "e" * 64
    assert ledger.pin["rootfs_path"] == str(next_rootfs)
    assert len(ledger.calls) == 4


@pytest.mark.skipif(os.name != "posix", reason="Linux-only WSL runtime module")
@pytest.mark.parametrize("scenario", ["missing", "disabled", "legacy", "foreign", "failed-stop"])
def test_retire_legacy_user_service(monkeypatch, scenario):
    from types import SimpleNamespace

    from potbot import wsl_core_runtime as runtime

    service = SimpleNamespace(pw_uid=1000, pw_name="synoperator", pw_dir="/home/synoperator")
    fields = {
        "LoadState": "loaded",
        "ActiveState": "active",
        "UnitFileState": "enabled",
        "FragmentPath": "/home/synoperator/.config/systemd/user/potbot.service",
        "ExecStart": "{ argv[]=/srv/potbot-debugger/venv/bin/python -m potbot.startup service run ; }",
    }
    if scenario == "missing":
        fields["LoadState"] = "not-found"
    elif scenario == "disabled":
        fields.update(ActiveState="inactive", UnitFileState="disabled")
    elif scenario == "foreign":
        fields["ExecStart"] = "/usr/bin/other"
    calls = []

    def show(command, **kwargs):
        assert command[-3:-1] == ["show", "potbot.service"]
        return SimpleNamespace(
            returncode=0, stdout="\n".join(f"{k}={v}" for k, v in fields.items())
        )

    def disable(command, **kwargs):
        calls.append(command[-3:])
        if scenario != "failed-stop":
            fields.update(ActiveState="inactive", UnitFileState="disabled")

    monkeypatch.setattr(runtime.subprocess, "run", show)
    monkeypatch.setattr(runtime, "_run", disable)
    if scenario in {"foreign", "failed-stop"}:
        with pytest.raises(runtime.CapabilityUnavailableError):
            runtime._retire_legacy_user_service(service)
    else:
        runtime._retire_legacy_user_service(service)
    assert calls == (
        [["disable", "--now", "potbot.service"]] if scenario in {"legacy", "failed-stop"} else []
    )


@pytest.mark.skipif(os.name != "posix", reason="Linux-only WSL runtime module")
@pytest.mark.parametrize(
    "scenario", ["bus-ready", "timeout-ready", "persistent", "denied", "malformed"]
)
def test_legacy_user_service_cold_bus_readiness(monkeypatch, scenario):
    from types import SimpleNamespace

    from potbot import wsl_core_runtime as runtime

    service = SimpleNamespace(pw_uid=1000, pw_name="synoperator", pw_dir="/home/synoperator")
    attempts = []
    delays = []
    mutations = []

    def show(command, **kwargs):
        attempts.append(command[-3:])
        assert command[-3:-1] == ["show", "potbot.service"]
        assert kwargs["timeout"] == 10
        assert kwargs["env"]["LC_ALL"] == "C"
        if scenario == "timeout-ready" and len(attempts) == 1:
            raise runtime.subprocess.TimeoutExpired(command, 10)
        if scenario == "persistent" or (scenario == "bus-ready" and len(attempts) <= 2):
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="Failed to connect to bus: No such file or directory\n",
            )
        if scenario == "denied":
            return SimpleNamespace(
                returncode=1, stdout="", stderr="Failed to connect to bus: Permission denied\n"
            )
        if scenario == "malformed":
            return SimpleNamespace(returncode=0, stdout="LoadState=error\n", stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout="LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n",
            stderr="",
        )

    monkeypatch.setattr(runtime.subprocess, "run", show)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    monkeypatch.setattr(runtime, "_run", lambda *args, **kwargs: mutations.append(args))
    if scenario in {"persistent", "denied", "malformed"}:
        with pytest.raises(runtime.CapabilityUnavailableError):
            runtime._retire_legacy_user_service(service)
    else:
        runtime._retire_legacy_user_service(service)
    count = {"bus-ready": 3, "timeout-ready": 2, "persistent": 6, "denied": 1, "malformed": 1}
    assert len(attempts) == count[scenario]
    assert delays == [2] * (count[scenario] - 1)
    assert not mutations


def test_source_archive_canonicalizes_only_hash_pinned_skeleton_bytes(tmp_path):
    import hashlib
    import tarfile

    from potbot.tools.agent_skeleton import _FILES, _TEMPLATE_ROOT
    from potbot.windows_core_runtime import _source_digest, _write_bundle

    source = tmp_path / "src/potbot/tools/agent_skeleton"
    source.mkdir(parents=True)
    name = ".bashrc"
    lf = (_TEMPLATE_ROOT / name).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(lf).hexdigest() == _FILES[name][1]
    path = source / name
    path.write_bytes(lf)
    digest = _source_digest(tmp_path, [path])
    path.write_bytes(lf.replace(b"\n", b"\r\n"))
    assert _source_digest(tmp_path, [path]) == digest
    bundle = tmp_path / "source.tar.gz"
    _write_bundle(tmp_path, [path], bundle)
    with tarfile.open(bundle, "r:gz") as archive:
        assert archive.extractfile(path.relative_to(tmp_path).as_posix()).read() == lf
    path.write_bytes(lf + b"# unauthorized content\n")
    with pytest.raises(StateMismatchError):
        _source_digest(tmp_path, [path])


def test_managed_native_owner_broker_private_key_and_scope(monkeypatch):
    import io
    from types import SimpleNamespace
    from uuid import uuid4

    from potbot import windows_core_runtime as runtime
    from potbot.syn_release import host

    workspace, principal = str(uuid4()), str(uuid4())
    python = "/var/lib/potbot/core-source/" + "a" * 64 + "/.venv/bin/python"
    key = "K" * 64
    calls = []

    class Pipe(io.BytesIO):
        def close(self):
            calls.append(("closed", self.getvalue()))
            super().close()

    manager = SimpleNamespace(
        command=lambda executable, args: [
            "wsl",
            "--distribution",
            "Potbot-SynOperator",
            "--user",
            host.OPERATOR_USER,
            "--cd",
            "/",
            "--exec",
            executable,
            *args,
        ]
    )

    # The fixed absolute command is checked by the real manager before elevation.
    def launch_checked(command, **kwargs):
        assert command[4] == "root" and command[8] == python
        assert command[9:13] == ["-I", "-B", "-m", "potbot.tools.managed_native_owner_broker"]
        assert command[-4:] == ["--workspace-id", workspace, "--principal-id", principal]
        assert key not in " ".join(command) and kwargs["env"] == {"SystemRoot": "fixture"}
        calls.append(("launch", command))
        return SimpleNamespace(
            stdin=Pipe(),
            stdout=io.BytesIO(b"POTBOT_NATIVE_OWNER_BROKER_READY\n"),
            poll=lambda: None,
            wait=lambda timeout: 0,
        )

    monkeypatch.setattr(
        host,
        "windows_environment",
        lambda: {"SystemRoot": "fixture", "POTBOT_DSN": "bad", "WSLENV": "bad"},
    )
    monkeypatch.setattr(runtime.subprocess, "Popen", launch_checked)
    with runtime._managed_native_owner_broker(manager, python, None, key) as endpoint:
        assert endpoint is None
    assert not calls
    with runtime._managed_native_owner_broker(
        manager, python, (workspace, principal), key
    ) as endpoint:
        assert (
            endpoint
            == f"/run/potbot-native-owner-{workspace.replace('-', '')}/controller/controller.sock"
        )
        assert len(calls) == 1
    assert calls[-1] == ("closed", key.encode() + b"\n")


def test_managed_native_owner_broker_denial_preserves_ordinary_core(monkeypatch):
    import io
    from types import SimpleNamespace
    from uuid import uuid4

    from potbot import windows_core_runtime as runtime
    from potbot.syn_release import host

    manager = SimpleNamespace(
        command=lambda executable, args: [
            "wsl",
            "--distribution",
            "Potbot-SynOperator",
            "--user",
            host.OPERATOR_USER,
            "--cd",
            "/",
            "--exec",
            executable,
            *args,
        ]
    )
    key = "A" * 64
    python = "/var/lib/potbot/core-source/" + "b" * 64 + "/.venv/bin/python"
    monkeypatch.setattr(host, "windows_environment", lambda: {})
    monkeypatch.setattr(
        runtime.subprocess,
        "Popen",
        lambda *_a, **_kw: SimpleNamespace(
            stdin=io.BytesIO(), stdout=io.BytesIO(), poll=lambda: 1, wait=lambda timeout: 1
        ),
    )
    with runtime._managed_native_owner_broker(
        manager, python, (str(uuid4()), str(uuid4())), key
    ) as endpoint:
        assert endpoint is None
