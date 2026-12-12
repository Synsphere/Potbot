"""Home may serve during signed WSL preparation, but Xpra must wait."""

import queue
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from potbot import core_runtime, service


@pytest.mark.parametrize("success", [True, False])
def test_home_stays_available_during_guest_preparation(tmp_path, monkeypatch, success):
    prepared = queue.Queue()
    config = service.ServiceConfig(
        str(uuid4()), str(uuid4()), str(tmp_path / "policy"), frontend_enabled=True
    )
    launches = []
    stages = []
    stopped = Mock()
    stopped.is_set.side_effect = lambda: stopped.wait.call_count >= 2
    lease = SimpleNamespace(stopped=stopped, check_stop=Mock())

    def launch(command, **options):
        launches.append(command)
        if command == ["qualified-guest"]:
            assert options["env"] == {"guest": "scoped"}
        return SimpleNamespace(
            pid=101, stdout=[], poll=lambda: None, terminate=lambda: None, wait=lambda **kwargs: 0
        )

    def tick(_seconds):
        if len(stages) == 2:
            assert stages[-1] == "wsl-preparing"
            assert any("serve" in cmd for cmd in launches)
            assert any("potbot.frontend_worker" in cmd for cmd in launches)
            assert ["qualified-guest"] not in launches
            result = SimpleNamespace(command=["qualified-guest"], environment={"guest": "scoped"})
            prepared.put((success, result if success else RuntimeError("private")))

    stopped.wait.side_effect = tick
    monkeypatch.setattr(service, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(service, "credential_profile", lambda: config.credential_profile)
    monkeypatch.setattr(service, "service_home", lambda: tmp_path)
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "EventLogger", Mock())
    monkeypatch.setattr(service, "_begin_windows", lambda *_: prepared)
    monkeypatch.setattr(service, "_service_command", lambda: ["python", "-m"])
    monkeypatch.setattr(service, "_api_allowed_origins", lambda _: ())
    monkeypatch.setattr(service, "_write_xpra_status", lambda *args: stages.append(args[2]))
    monkeypatch.setattr(service, "_xpra_health", lambda *_: True)
    monkeypatch.setattr(
        service, "subprocess", SimpleNamespace(Popen=launch, PIPE=-1, DEVNULL=-3, STDOUT=-2)
    )
    monkeypatch.setattr(core_runtime, "frontend_bridge_environment", lambda *_: {})
    assert service._supervise_owned(config, lease) == 0
    assert launches.count(["qualified-guest"]) == int(success)
    assert stages[-2] == ("ready" if success else "wsl-preparation-failed")
