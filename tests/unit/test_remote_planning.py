"""Shared planning, scoped HTTP boundaries and exact native response projection."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from potbot.api.remote_workspaces_cli import plan_from_file
from potbot.api.ui_settings import register_settings_routes
from potbot.desktop_provisioning_state import PlanningJournal, imported_observation
from potbot.desktop_settings_client import (
    NativeConnection,
    NativeSettingsClient,
    NativeSettingsError,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError, InvalidInputError, ScopeDeniedError
from potbot.tools.remote_planning import plan_from_value, scoped_preview

TOKEN = "public-test-token-" * 3
ORIGIN = "http://127.0.0.1:3100"
PATH = "/v1/ui/swarm/provisioning/preview"


def planning_input(context=None):
    fixture = (
        Path(__file__).resolve().parents[2] / "examples/remote-workspaces/planning-fixture.json"
    )
    value = json.loads(fixture.read_text(encoding="utf-8"))
    if context:
        value["node"]["workspace_id"] = str(context.workspace_id)
        value["node"]["owner_principal_id"] = str(context.principal_id)
    return value


class ReadOnlyDatabase:
    def __init__(self):
        self.contexts = []

    @contextmanager
    def transaction(self, context):
        self.contexts.append(context)
        yield object()  # No SQL command or administrative interface exists.


def api(database=None, context=None):
    value = planning_input()
    context = context or WorkspaceContext(
        UUID(value["node"]["workspace_id"]), UUID(value["node"]["owner_principal_id"])
    )
    database = database or ReadOnlyDatabase()
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def errors(_request, error):
        return JSONResponse(
            {"error": error.code.value},
            status_code=400 if isinstance(error, InvalidInputError) else 403,
        )

    def authenticate(header):
        if header != "Bearer " + TOKEN:
            raise ScopeDeniedError("No scope")
        return context

    register_settings_routes(app, database, authenticate, (ORIGIN,), context.workspace_id, None)
    return TestClient(app), context, database


def headers():
    return {"Authorization": "Bearer " + TOKEN, "Origin": ORIGIN}


def test_http_preview_and_cli_share_exact_manifest_without_sql_writes():
    http, context, db = api()
    with http:
        response = http.post(PATH, headers=headers(), json=planning_input(context))
    assert response.status_code == 200
    plan = response.json()["plan"]
    fixture = (
        Path(__file__).resolve().parents[2] / "examples/remote-workspaces/planning-fixture.json"
    )
    assert plan == plan_from_file(fixture)
    assert response.json() == scoped_preview(context, planning_input(context))
    assert db.contexts == [context]
    assert plan["manifest"]["apply_available"] is False
    assert not any(plan["manifest"]["capability_readiness"].values())
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("change", ["workspace", "principal", "target"])
def test_http_preview_rejects_forged_scope(change):
    http, context, _db = api()
    value = planning_input(context)
    if change == "target":
        value["target_workspace_id"] = str(context.workspace_id)
    else:
        value["node"]["workspace_id" if change == "workspace" else "owner_principal_id"] = str(
            uuid4()
        )
    with http:
        assert http.post(PATH, headers=headers(), json=value).status_code == 403


@pytest.mark.parametrize("change", ["no_bearer", "bad_origin", "query", "duplicate_authorization"])
def test_http_preview_reuses_existing_scope_and_origin_boundary(change):
    http, _context, db = api()
    selected = headers()
    url = PATH
    if change == "no_bearer":
        selected.pop("Authorization")
    elif change == "bad_origin":
        selected["Origin"] = "https://unapproved.invalid"
    elif change == "query":
        url += "?workspace=other"
    else:
        selected = [("Authorization", "Bearer " + TOKEN), ("Authorization", "Bearer " + TOKEN)]
    with http:
        assert http.post(url, headers=selected, json=planning_input()).status_code in {400, 403}
    assert not db.contexts


@pytest.mark.parametrize(
    "raw",
    [b'{"node":{},"node":{}}', b'{"node":NaN}', b"x" * 65_537, b'{"private_key":"DO-NOT-REFLECT"}'],
    ids=["duplicate", "nonfinite", "oversized", "private-field"],
)
def test_http_preview_rejects_ambiguous_oversized_or_private_inputs(raw):
    http, _context, _db = api()
    with http:
        response = http.post(
            PATH, headers={**headers(), "Content-Type": "application/json"}, content=raw
        )
    assert response.status_code == 400
    assert "DO-NOT-REFLECT" not in response.text


@pytest.mark.parametrize("change", ["extra", "apply", "scope", "hash", "root", "facts"])
def test_native_client_rejects_any_unreviewed_or_escalated_response(change):
    value = planning_input()
    context = WorkspaceContext(
        UUID(value["node"]["workspace_id"]), UUID(value["node"]["owner_principal_id"])
    )
    calls = []

    def transport(method, url, request_headers, body):
        calls.append((method, url, request_headers, body))
        reply = scoped_preview(context, value)
        if change == "extra":
            reply["private_diagnostic"] = "PRIVATE"
        elif change == "scope":
            reply["principalId"] = str(uuid4())
        elif change == "hash":
            reply["plan"]["manifest_sha256"] = "d" * 64
        elif change == "apply":
            reply["plan"]["manifest"]["apply_available"] = True
        elif change == "root":
            reply["plan"]["manifest"]["project_root"] = "/unreviewed"
        else:
            reply["plan"]["manifest"]["observation"]["boot_id"] = str(uuid4())
        return 200, json.dumps(reply).encode()

    client = NativeSettingsClient(
        NativeConnection(
            str(context.workspace_id),
            "Fixture",
            "http://127.0.0.1:8765",
            TOKEN,
            ORIGIN,
            str(context.principal_id),
        ),
        transport,
    )
    # Catalogue projection has its own established tests. Keep this regression
    # focused on exact submitted-input/response binding and the POST transport.
    client.read = lambda *_args: {"principalId": str(context.principal_id)}
    with pytest.raises(NativeSettingsError, match="invalid scoped response"):
        client.preview_remote(str(context.principal_id), value)
    assert len(calls) == 1 and calls[0][0] == "POST"
    assert "X-Potbot-Setup-Token" not in calls[0][2]


def test_saved_review_restores_exact_ids_scope_and_changed_pin_versions(tmp_path):
    value = planning_input()
    workspace, principal = value["node"]["workspace_id"], value["node"]["owner_principal_id"]
    journal = PlanningJournal(tmp_path / "private/plans")
    first = journal.save(workspace, principal, value)
    assert journal.save(workspace, principal, value) == first
    changed = copy.deepcopy(value)
    changed["releases"][0]["payload_sha256"] = "d" * 64
    second = journal.save(workspace, principal, changed)
    assert first["manifestSha256"] != second["manifestSha256"]
    assert {row["manifestSha256"] for row in journal.load(workspace, principal)} == {
        first["manifestSha256"],
        second["manifestSha256"],
    }
    assert journal.load(str(uuid4()), principal) == []
    assert journal.load(workspace, str(uuid4())) == []
    record = next(journal.storage.directory.iterdir())
    document = json.loads(record.read_bytes())
    document["review"]["input"]["project_root"] = "/changed"
    record.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(NativeSettingsError):
        journal.load(workspace, principal)


def test_imported_host_probe_is_bounded_and_always_a_supplied_observation(tmp_path):
    path = tmp_path / "probe.json"
    facts = planning_input()["observation"]
    path.write_text(
        json.dumps(
            {
                "result": {
                    "schema": "workspace.host-observation/1",
                    "source": "local_native_probe",
                    "pid": 1,
                    "observed_at": "2026-11-29T00:00:00+00:00",
                    "observation": facts,
                    "remote_route_qualified": False,
                }
            }
        ),
        encoding="utf-8",
    )
    assert imported_observation(path) == facts
    path.write_bytes(b"x" * 65_537)
    with pytest.raises(NativeSettingsError):
        imported_observation(path)
    path.write_text('{"system":"Linux","system":"Windows"}', encoding="utf-8")
    with pytest.raises(NativeSettingsError):
        imported_observation(path)


def test_partial_facts_and_changed_input_never_enable_apply():
    value = planning_input()
    value["observation"]["available_disk_bytes"] = 0
    preview = plan_from_value(value)
    assert "insufficient_installation_disk" in preview["manifest"]["host_fact_blockers"]
    assert not preview["manifest"]["apply_available"]
