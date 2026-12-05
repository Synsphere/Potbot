"""Native inventory selection preserves scope/configuration and never restarts services."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from potbot import service, service_inventory
from potbot.domain.errors import InvalidInputError, RevisionConflictError, ScopeDeniedError
from potbot.tools.local_inventory import InventoryProfile, inspect_local


@pytest.fixture
def installation(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setenv("POTBOT_CREDENTIAL_PROFILE", "default")
    config = service.ServiceConfig(
        str(uuid4()),
        str(uuid4()),
        str(tmp_path / "providers.json"),
        schema="retained_scope",
        workflow_revalidation=True,
    )
    service._atomic_configuration(config)
    project = tmp_path / "project"
    (project / "models").mkdir(parents=True)
    (project / "packages/example.dist-info").mkdir(parents=True)
    (project / "packages/example.dist-info/METADATA").write_text("Name: example\nVersion: 2.0\n")
    profile = tmp_path / "inventory.json"
    value = {
        "schema": "potbot-local-inventory/v1",
        "workspace_id": config.workspace_id,
        "project_root": str(project),
        "node_label": "Native fixture backend",
        "model_roots": ["models"],
        "tool_roots": ["packages"],
    }
    profile.write_text(json.dumps(value))
    scope = (config.workspace_id, config.principal_id, "http://127.0.0.1:8765")
    return config, profile, value, scope


def test_selection_is_reviewed_without_scanning_and_preserves_other_configuration(
    installation, monkeypatch
):
    config, profile, _value, scope = installation
    original = service.config_path().read_bytes()
    monkeypatch.setattr(service, "manager_action", lambda *_: pytest.fail("service restart"))
    monkeypatch.setattr(
        "potbot.tools.local_inventory.inspect_local", lambda *_: pytest.fail("scan")
    )
    selected = service_inventory.review(*scope, profile)
    assert service.config_path().read_bytes() == original
    assert selected["modelRoots"] == ["models"] and selected["toolRoots"] == ["packages"]
    result = service_inventory.apply(*scope, selected)
    assert result["changed"] and result["applies_on_next_start"]
    assert not result["service_restarted"] and not result["roots_scanned"]
    saved = service.ServiceConfig.load(service.config_path())
    assert replace(saved, inventory_profile=None) == config
    assert saved.inventory_profile == str(profile)
    assert not service_inventory.apply(*scope, service_inventory.review(*scope, profile))["changed"]


@pytest.mark.parametrize("field", ["workspace", "principal", "endpoint", "credential"])
def test_foreign_native_scope_cannot_select_local_inventory(installation, monkeypatch, field):
    _config, profile, _value, scope = installation
    original = service.config_path().read_bytes()
    candidate = list(scope)
    if field == "workspace":
        candidate[0] = str(uuid4())
    elif field == "principal":
        candidate[1] = str(uuid4())
    elif field == "endpoint":
        candidate[2] = "https://remote.fixture.invalid"
    else:
        monkeypatch.setenv("POTBOT_CREDENTIAL_PROFILE", "other-profile")
    with pytest.raises(ScopeDeniedError):
        service_inventory.review(*candidate, profile)
    assert service.config_path().read_bytes() == original


@pytest.mark.parametrize("mutation", ["workspace", "outside_models", "too_large"])
def test_invalid_profile_is_rejected_without_a_configuration_write(installation, mutation):
    _config, profile, value, scope = installation
    original = service.config_path().read_bytes()
    if mutation == "workspace":
        value["workspace_id"] = str(uuid4())
    elif mutation == "outside_models":
        value["model_roots"] = ["packages"]
    profile.write_text(json.dumps(value) if mutation != "too_large" else " " * 65537)
    with pytest.raises((InvalidInputError, ScopeDeniedError)):
        service_inventory.review(*scope, profile)
    assert service.config_path().read_bytes() == original


def test_profile_or_service_changes_invalidate_the_review(installation):
    config, profile, value, scope = installation
    selected = service_inventory.review(*scope, profile)
    original = service.config_path().read_bytes()
    value["node_label"] = "Changed after review"
    profile.write_text(json.dumps(value))
    with pytest.raises(RevisionConflictError):
        service_inventory.apply(*scope, selected)
    assert service.config_path().read_bytes() == original
    selected = service_inventory.review(*scope, profile)
    service._atomic_configuration(replace(config, log_content=True))
    changed = service.config_path().read_bytes()
    with pytest.raises(RevisionConflictError):
        service_inventory.apply(*scope, selected)
    assert service.config_path().read_bytes() == changed


def test_atomic_compare_rejects_a_change_between_review_and_write(installation):
    config, _profile, _value, scope = installation
    reviewed = service_inventory.current(*scope)
    service._atomic_configuration(replace(config, log_content=True))
    changed = service.config_path().read_bytes()
    with pytest.raises(RevisionConflictError):
        service._atomic_configuration(
            replace(config, port=9001), expected_sha256=reviewed["configSha256"]
        )
    assert service.config_path().read_bytes() == changed


def test_cli_selection_and_disable_use_the_same_scope_without_starting(
    installation, monkeypatch, capsys
):
    config, profile, _value, scope = installation
    monkeypatch.setattr(service, "manager_action", lambda *_: pytest.fail("service restart"))
    assert service.main(["inventory", "--profile", str(profile)]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["inventory_profile_configured"]
    selected = InventoryProfile.read(profile, UUID(scope[0]))
    observed = inspect_local(selected, "tools")
    assert observed["status"] == "observed" and observed["items"][0]["name"] == "example"
    assert service.main(["inventory", "--disable"]) == 0
    assert not json.loads(capsys.readouterr().out)["data"]["inventory_profile_configured"]
    assert service.ServiceConfig.load(service.config_path()) == config


@pytest.mark.parametrize("selection", ["relative.json", "", 23, "/profile\n.json"])
def test_service_profile_paths_require_absolute_bounded_text(installation, selection):
    config, _profile, _value, _scope = installation
    with pytest.raises(InvalidInputError):
        replace(config, inventory_profile=selection).validate()


def test_legacy_configuration_still_loads_without_inventory_field(installation):
    config, _profile, _value, _scope = installation
    value = json.loads(service.config_path().read_bytes())
    del value["inventory_profile"]
    assert service.ServiceConfig.from_bytes(json.dumps(value).encode()) == config


def test_managed_api_receives_inventory_profile_but_workers_do_not(installation, monkeypatch):
    config, profile, _value, _scope = installation
    stopped = threading.Event()
    calls = []
    monkeypatch.setattr(
        service,
        "threading",
        SimpleNamespace(
            Thread=lambda **_: SimpleNamespace(start=lambda: None), Lock=threading.Lock
        ),
    )

    def popen(command, **options):
        calls.append(command)
        assert "POTBOT_ADMIN_DSN" not in options["env"]
        if len(calls) == 3:
            stopped.set()
        return SimpleNamespace(pid=len(calls), poll=lambda: 0, wait=lambda **_: 0)

    monkeypatch.setattr(service.subprocess, "Popen", popen)
    chosen = replace(config, workflow_revalidation=False, inventory_profile=str(profile))
    assert (
        service._supervise_owned(chosen, SimpleNamespace(stopped=stopped, check_stop=lambda: None))
        == 0
    )
    assert calls[0][calls[0].index("--inventory-profile") + 1] == str(profile)
    assert all("--inventory-profile" not in command for command in calls[1:])
    profile.write_text("{}")
    with pytest.raises(InvalidInputError):
        service._supervise_owned(chosen, SimpleNamespace(stopped=stopped, check_stop=lambda: None))
    assert len(calls) == 3
