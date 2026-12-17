"""Service-manager and native credential installation never need privileged CI."""

from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from potbot import service
from potbot.credentials import CredentialStore
from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.models.hosted_policy import HostedPolicy
from potbot.service_credentials import ServiceCredentials


@pytest.fixture
def supervisor_profile(monkeypatch, tmp_path):
    # A test supervisor must never claim the user's desktop lease or put
    # pytest itself inside a Windows process job that lasts until exit.
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr("potbot.windows_process_job.contain_service_process", lambda: None)
        monkeypatch.setattr("potbot.instance.InstanceLease.retain_until_exit", lambda self: None)


def test_configuration_round_trip_permissions_and_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    policy = tmp_path / "providers.json"
    policy.write_text(json.dumps(HostedPolicy().to_dict()))
    config = service.ServiceConfig(str(uuid4()), str(uuid4()), str(policy))
    with patch.object(os, "open", wraps=os.open) as opened:
        service._atomic_configuration(config)
    assert service.ServiceConfig.load(service.config_path()) == config
    # NTFS does not expose group/other permissions in stat(). Check the
    # private, exclusive create request everywhere and the POSIX mode there.
    assert any(
        args[0].name.startswith(".config-") and args[1] & os.O_EXCL and args[2] == 0o600
        for args, _ in opened.call_args_list
    )
    if os.name == "posix":
        assert service.config_path().stat().st_mode & 0o077 == 0
    with pytest.raises(InvalidInputError):
        service.ServiceConfig(str(uuid4()), str(uuid4()), "relative/path").validate()


def test_install_generates_token_once_and_uses_user_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "resolve_postgres_dsn", lambda *a, **k: "postgresql://fake")
    monkeypatch.setattr(service, "_manager", lambda: "systemd_user")
    installed: list[str] = []
    monkeypatch.setattr(service, "install_manager", lambda **kwargs: installed.append("installed"))
    monkeypatch.setattr(service, "manager_action", installed.append)
    fake_db = SimpleNamespace(transaction=lambda _ctx: _null_context())
    monkeypatch.setattr("potbot.persistence.database.Database", lambda *a, **k: fake_db)
    monkeypatch.setattr(service, "_token_store", lambda: (True, "safe-key-not-in-config"))
    policy = tmp_path / "providers.json"
    policy.write_text(json.dumps(HostedPolicy().to_dict()))
    opts = SimpleNamespace(
        workspace_id=uuid4(),
        principal_id=uuid4(),
        provider_policy=policy,
        schema="potbot",
        host="127.0.0.1",
        port=8765,
        allowed_origin=[],
        log_content=False,
        migrate=False,
        no_start=False,
        replace=False,
        download_embeddings=False,
        operator_manifest=None,
    )
    assert service.install(opts)["started"] is True
    assert installed == ["installed", "start"]
    assert "safe-key-not-in-config" not in service.config_path().read_text()
    with pytest.raises(InvalidInputError):
        service.install(opts)


def test_install_token_is_readable_by_the_selected_service_profile(monkeypatch):
    values: dict[tuple[str, str], str] = {}
    vault = SimpleNamespace(
        get_password=lambda name, account: values.get((name, account)),
        set_password=lambda name, account, value: values.__setitem__((name, account), value),
    )
    monkeypatch.setattr("potbot.credentials.native_backend", lambda: vault)
    monkeypatch.setenv("POTBOT_CREDENTIAL_PROFILE", "managed-wsl")
    monkeypatch.delenv("POTBOT_API_TOKEN", raising=False)
    CredentialStore().set("api.access_token", "existing-default-token-" * 2)

    created, token = service._token_store()

    assert created and token
    assert ServiceCredentials().resolve("secret://api/access-token") == token
    assert CredentialStore().get("api.access_token") == "existing-default-token-" * 2
    assert service._token_store() == (False, None)


class _null_context:
    def __enter__(self):
        return None

    def __exit__(self, *args):
        return False


def test_service_unit_keeps_user_service_settings(monkeypatch, tmp_path):
    directory = tmp_path / "workspace with %"
    monkeypatch.setattr(service, "project_root", lambda: directory)
    monkeypatch.setenv("POTBOT_CREDENTIAL_PROFILE", "managed-wsl")
    unit = service._systemd_unit()
    assert f"WorkingDirectory={str(directory).replace('%', '%%')}" in unit.splitlines()
    assert "--user" not in unit
    assert "NoNewPrivileges=true" in unit
    assert "Environment=POTBOT_CREDENTIAL_PROFILE=managed-wsl" in unit.splitlines()
    assert "potbot.startup" in unit
    assert "Restart=on-failure" in unit


def test_service_unit_preserves_the_virtualenv_interpreter(monkeypatch, tmp_path):
    base = tmp_path / "base-python"
    base.touch()
    executable = tmp_path / "venv-python"
    try:
        executable.symlink_to(base)
    except OSError:
        pytest.skip("The test host does not support creating symlinks")
    monkeypatch.setattr(service.sys, "executable", str(executable))
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    escaped = str(executable).replace("\\", "\\\\")
    assert service._service_command()[0] == str(executable)
    assert f'ExecStart="{escaped}"' in service._systemd_unit()


def test_model_install_and_service_status_parse_without_vault(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    assert service.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["configured"] is False


@pytest.mark.parametrize(
    ("probe_results", "worker_exits", "worker_events"),
    [
        ((False,), False, ["service.worker_blocked"]),
        ((True,), False, ["service.worker_accounting_ready"]),
        ((True, False), True, ["service.worker_accounting_ready", "service.worker_blocked"]),
    ],
)
def test_installed_worker_waits_for_live_scoped_accounting(
    monkeypatch, tmp_path, supervisor_profile, probe_results, worker_exits, worker_events
):
    from potbot.tools import operator_attachment_s13, operator_cli, worker_telemetry

    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda: "default")
    monkeypatch.setattr(service.signal, "signal", lambda *args: None)
    workspace = uuid4()
    paths = SimpleNamespace(
        workspace_id=workspace,
        image_digest="a" * 64,
        qualification_sha256="b" * 64,
        **{
            name: tmp_path / name
            for name in (
                "rootfs",
                "home",
                "model_staging",
                "shared_models",
                "shared_tools",
                "ai_config_dir",
                "ai_history_dir",
            )
        },
    )
    for path in vars(paths).values():
        if hasattr(path, "mkdir"):
            path.mkdir()
    monkeypatch.setattr(operator_cli, "parse_manifest", lambda path: paths)
    monkeypatch.setattr(operator_attachment_s13, "mount_fingerprint", lambda *paths: "c" * 64)
    monkeypatch.setattr(
        operator_attachment_s13,
        "OperatorAttachmentClient",
        lambda **kwargs: SimpleNamespace(
            mounts_sha256=kwargs["mounts_sha256"],
            healthy=lambda: True,
            require_healthy=lambda: None,
        ),
    )
    sequence = []

    class Stop:
        count = 0

        def is_set(self):
            return self.count >= 3

        def wait(self, delay):
            self.count += 1

        def set(self):
            self.count = 3

    monkeypatch.setattr(
        service,
        "threading",
        SimpleNamespace(
            Event=Stop,
            Thread=lambda **kw: SimpleNamespace(start=lambda: None),
            Lock=threading.Lock,
        ),
    )

    def popen(command, **kwargs):
        name = command[3]
        sequence.append(name)
        return SimpleNamespace(
            pid=2,
            poll=lambda: 1 if name == "jobs" and worker_exits else None,
            terminate=lambda: None,
            wait=lambda **kw: 0,
        )

    results = iter(probe_results)

    def qualify(endpoint):
        sequence.append("probe")
        if not next(results):
            raise CapabilityUnavailableError("Scoped accounting not available")

    monkeypatch.setattr(service.subprocess, "Popen", popen)
    monkeypatch.setattr(worker_telemetry, "qualify_scoped_worker", qualify)
    config = service.ServiceConfig(
        str(workspace),
        str(uuid4()),
        str(tmp_path / "policy.json"),
        operator_manifest=str(tmp_path / "operator.json"),
        scoped_worker_launcher=True,
    )
    assert service._supervise(config) == 0
    assert sequence == (
        ["operator", "serve", "probe"]
        + (["jobs"] if probe_results[0] else [])
        + ["atomic-graphs"]
        + (["probe"] if worker_exits else [])
    )
    records = (service.service_home() / "supervisor.jsonl").read_text().splitlines()
    events = [json.loads(line)["event"] for line in records]
    assert [event for event in events if event.startswith("service.worker_")] == worker_events


def test_systemd_user_service_only_loads_scoped_monitor_settings_when_requested():
    from potbot.tools.scoped_provision import ENV_FILE

    directive = f"EnvironmentFile=-{ENV_FILE}"
    assert directive not in service._systemd_unit()
    assert directive in service._systemd_unit(scoped_worker_launcher=True)


def test_debugger_child_is_started_once_and_requires_explicit_recovery(
    monkeypatch, tmp_path, supervisor_profile
):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda: "default")
    monkeypatch.setattr(service.signal, "signal", lambda *args: None)
    commands = []

    class Stop:
        count = 0

        def is_set(self):
            return self.count >= 3

        def wait(self, _):
            self.count += 1

    def popen(command, **_):
        commands.append(command)
        return SimpleNamespace(
            pid=3,
            poll=lambda: 2 if command[2] == "potbot.debugging.service" else None,
            terminate=lambda: None,
            wait=lambda **_: 0,
        )

    monkeypatch.setattr(
        service,
        "threading",
        SimpleNamespace(
            Event=Stop,
            Thread=lambda **_: SimpleNamespace(start=lambda: None),
            Lock=threading.Lock,
        ),
    )
    monkeypatch.setattr(service.subprocess, "Popen", popen)
    registration = tmp_path / "registration.json"
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "policy.json"),
        debugger_forwarding=str(registration),
    )
    assert service._supervise(config) == 0
    debugger = [command for command in commands if command[2] == "potbot.debugging.service"]
    assert len(debugger) == 1
    assert debugger[0][-2:] == ["--registration", str(registration)]
    records = (service.service_home() / "supervisor.jsonl").read_text().splitlines()
    stops = [json.loads(record) for record in records if "service.debugger_stopped" in record]
    assert len(stops) == 1 and stops[0]["recovery_required"] is True


def test_revalidation_setting_preserves_scope_and_applies_on_next_start(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda *_: "default")
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        schema="custom",
        port=9000,
    )
    service._atomic_configuration(config)
    path = service.config_path()
    legacy = json.loads(path.read_text())
    del legacy["workflow_revalidation"]
    path.write_text(json.dumps(legacy))
    assert service.ServiceConfig.load(path) == config
    assert service.main(["revalidation", "enable"]) == 0
    result = json.loads(capsys.readouterr().out)["data"]
    assert result == {
        "workflow_revalidation_configured": True,
        "changed": True,
        "applies_on_next_start": True,
    }
    enabled = service.ServiceConfig.load(path)
    assert enabled.workflow_revalidation
    assert service.replace(enabled, workflow_revalidation=False) == config
    assert service.main(["revalidation", "disable"]) == 0
    assert service.ServiceConfig.load(path) == config


@pytest.mark.parametrize(
    ("frontend", "explicit", "expected"),
    [
        (False, (), ()),
        (False, ("https://operator.example",), ("https://operator.example",)),
        (
            True,
            (),
            (
                "http://127.0.0.1:8765",
                "http://localhost:8765",
                "http://127.0.0.1:3100",
                "http://localhost:3100",
            ),
        ),
        (
            True,
            ("https://operator.example", "http://localhost:3100"),
            ("https://operator.example", "http://localhost:3100", "http://127.0.0.1:3100"),
        ),
    ],
)
def test_supervised_api_admits_the_exact_workbench_origins_only_when_enabled(
    tmp_path, frontend, explicit, expected
):
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        frontend_enabled=frontend,
        allowed_origins=explicit,
    )
    assert service._api_allowed_origins(config) == expected
    assert config.allowed_origins == explicit


def test_service_restarts_only_the_exited_scoped_revalidation_child(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda *_: "default")
    monkeypatch.setenv("POTBOT_ADMIN_DSN", "administrative-dsn-must-not-reach-child")
    launched = []
    terminated = []

    class Stop:
        count = 0

        def is_set(self):
            return self.count >= 2

        def wait(self, _):
            self.count += 1

    def popen(command, **options):
        launched.append(command)
        assert "POTBOT_ADMIN_DSN" not in options["env"]
        is_revalidation = command[3] == "worker"
        died = is_revalidation and sum(c[3] == "worker" for c in launched) == 1
        return SimpleNamespace(
            pid=len(launched),
            returncode=1 if died else None,
            poll=lambda: 1 if died else None,
            terminate=lambda: terminated.append(command[3]),
            wait=lambda **_: 0,
        )

    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        schema="scoped_schema",
        workflow_revalidation=True,
    )
    monkeypatch.setattr(service.subprocess, "Popen", popen)
    monkeypatch.setattr(
        service,
        "threading",
        SimpleNamespace(
            Thread=lambda **kw: SimpleNamespace(start=lambda: None),
            Lock=threading.Lock,
        ),
    )
    assert (
        service._supervise_owned(config, SimpleNamespace(stopped=Stop(), check_stop=lambda: None))
        == 0
    )
    assert [command[3] for command in launched] == [
        "serve",
        "jobs",
        "atomic-graphs",
        "worker",
        "worker",
    ]
    assert (
        launched[-2][4:]
        == launched[-1][4:]
        == [
            "--workspace-id",
            config.workspace_id,
            "--principal-id",
            config.principal_id,
            "--schema",
            "scoped_schema",
            "revalidate",
        ]
    )
    assert terminated == ["serve", "jobs", "atomic-graphs", "worker"]


def test_revalidation_child_waits_for_schema_and_authority_without_restarting(monkeypatch, capsys):
    from potbot.domain.errors import ScopeDeniedError
    from potbot.persistence import worker_cli

    context = object()
    calls = []
    handlers = {}

    def install_handler(sig, handler):
        handlers[sig] = handler
        return worker_cli.signal.SIG_DFL

    def require_schema(actor):
        assert actor is context
        calls.append("schema")
        if calls.count("schema") < 3:
            raise CapabilityUnavailableError("test schema")

    def run_once(actor, *, lease_seconds):
        assert actor is context and lease_seconds == 30
        calls.append("worker")
        if calls.count("worker") == 1:
            raise ScopeDeniedError("test vault")
        handlers[worker_cli.signal.SIGTERM](worker_cli.signal.SIGTERM, None)
        return {"status": "completed"}

    pauses = []
    monkeypatch.setattr(worker_cli.signal, "signal", install_handler)
    monkeypatch.setattr(worker_cli.time, "sleep", pauses.append)
    worker = SimpleNamespace(require_schema=require_schema, run_once=run_once)
    assert worker_cli._run_revalidation(worker, context, 30) == 0
    assert calls == ["schema", "schema", "schema", "worker", "worker"]
    assert pauses == [5, 5, 5]
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(msg["state"], msg["reason"]) for msg in messages[:3]] == [
        ("waiting", "schema_unavailable"),
        ("waiting", "authority_unavailable"),
        ("resumed", None),
    ]
    assert messages[3]["result"] == {"status": "completed"}
