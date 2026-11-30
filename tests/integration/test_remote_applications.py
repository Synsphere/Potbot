"""Actual owner/setup/Origin/PostgreSQL application intents; native RPC is synthetic."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from potbot.controller import remote_applications as applications
from potbot.controller.remote_connections import RemoteConnections
from potbot.controller.remote_workspaces import install_control_grant
from potbot.domain.errors import IndeterminateExecutionError
from potbot.domain.remote_execution import TargetAuthority
from potbot.domain.serialization import content_hash
from potbot.persistence.database import admin_connection
from potbot.tools.remote_workspace_runner import control_lease
from tests.integration.test_live_controls import HEADERS, SETUP, client_for
from tests.integration.test_remote_connections import PATH, prepared_connector

pytestmark = pytest.mark.postgres


@pytest.fixture
def native_apps(app_env, monkeypatch):
    accepted, operator, grant = prepared_connector(app_env)
    RemoteConnections(app_env.db).request(app_env.context, accepted, SETUP)
    assert operator.process(accepted["requestId"])["state"] == "connected"
    updated = replace(
        grant,
        revision=2,
        revocation_generation=2,
        permissions=(
            "workspace.inspect",
            "tool.execute",
            "apps.view",
            "apps.input",
            "apps.launch",
            "apps.terminate",
        ),
    )
    with admin_connection(app_env.admin_dsn, app_env.schema) as connection:
        install_control_grant(connection, updated)
    profile = operator.profile
    # The connector fixture intentionally omits fields it never consumes.
    # Application leases bind the real Home profile's complete owner scope.
    profile.value.update(
        workspace_id=str(app_env.context.workspace_id),
        principal_id=str(app_env.context.principal_id),
    )
    profile.value["operations"] = [
        {
            "kind": "application",
            "name": "Native fixture app",
            "version": "1.0",
            "native": {"operation_id": "12" * 32, "installation_sha256": "34" * 32},
        }
    ]
    authority = TargetAuthority(
        UUID(profile.value["target_workspace_id"]),
        UUID(profile.value["node_id"]),
        app_env.context.workspace_id,
        UUID(profile.value["source_node_id"]),
        "ab" * 32,
    )

    class NativeFixture:
        def __init__(self):
            self.calls = []
            self.sessions = {}
            self.starts = 0
            self.unknown = False
            self.epoch = str(uuid4())

        def grant(self):
            return operator.grant()

        def call(self, method, params):
            lease = params["launch"]["lease"] if method == "apps.start" else params["lease"]
            permission = {
                "apps.list": "apps.view",
                "apps.start": "apps.launch",
                "apps.status": "apps.view",
                "apps.stop": "apps.terminate",
            }[method]
            control_lease(lease, authority, "ab" * 32, self.grant(), permission=permission)
            self.calls.append(method)
            if method == "apps.list":
                result = {
                    "guiEpoch": self.epoch,
                    "items": list(self.sessions.values())[
                        params["offset"] : params["offset"] + params["limit"]
                    ],
                    "offset": params["offset"],
                    "total": len(self.sessions),
                    "inputLeased": False,
                    "maxSessionSeconds": 3600,
                }
            elif method == "apps.start":
                selected = params["launch"]
                with app_env.db.transaction(app_env.context) as connection:
                    intent = connection.execute(
                        "SELECT result FROM command_results WHERE workspace_id=%s AND operation='remote_applications/v1' "
                        "AND idempotency_key=%s",
                        (
                            app_env.context.workspace_id,
                            str(app_env.context.principal_id) + ":" + selected["sessionId"],
                        ),
                    ).fetchone()
                    assert (
                        intent and intent["result"]["review"]["requestId"] == selected["sessionId"]
                    )
                if selected["sessionId"] not in self.sessions:
                    now = datetime.now(UTC).isoformat()
                    self.sessions[selected["sessionId"]] = {
                        "sessionId": selected["sessionId"],
                        "state": "running",
                        "sequence": 1,
                        "pid": 4242,
                        "reason": "original_application_running",
                        "createdAt": now,
                        "updatedAt": now,
                        **{
                            key: selected[key]
                            for key in (
                                "operationId",
                                "installationSha256",
                                "environmentSha256",
                                "guiEpoch",
                            )
                        },
                    }
                    self.starts += 1
                result = self.sessions[selected["sessionId"]]
                if self.unknown:
                    self.unknown = False
                    raise IndeterminateExecutionError("PRIVATE synthetic native reply loss")
            else:
                result = self.sessions[params["sessionId"]]
                if method == "apps.stop":
                    result.update(
                        state="closed",
                        sequence=result["sequence"] + 1,
                        pid=None,
                        reason="owner_requested_stop",
                    )
            return SimpleNamespace(result=result)

    native = NativeFixture()
    monkeypatch.setattr(applications, "installed_profile", lambda context, node: profile)
    monkeypatch.setattr(applications, "NativeRouteProxy", lambda selected: native)
    connection = RemoteConnections(app_env.db).read(app_env.context, accepted["requestId"])
    selected = {
        "requestId": str(uuid4()),
        "action": "launch",
        "confirm": True,
        "connectionRequestId": accepted["requestId"],
        "connectionId": connection["receipt"]["connectionId"],
        "nodeId": connection["nodeId"],
        "profileSha256": profile.sha256,
        "operationId": "12" * 32,
        "installationSha256": "34" * 32,
        "environmentSha256": profile.value["environment_sha256"],
        "guiEpoch": native.epoch,
    }
    return native, selected, PATH + "/" + accepted["requestId"]


def test_actual_application_setup_origin_boundary_and_committed_intent_before_native_launch(
    app_env, native_apps
):
    native, review, path = native_apps
    with client_for(app_env) as http:
        assert (
            http.post(
                path + "/application-commands",
                headers={k: v for k, v in HEADERS.items() if k != "X-Potbot-Setup-Token"},
                json=review,
            ).status_code
            == 403
        )
        assert (
            http.post(
                path + "/application-commands",
                headers={**HEADERS, "Origin": "https://foreign.invalid"},
                json=review,
            ).status_code
            == 403
        )
        assert native.calls == []
        response = http.post(path + "/application-commands", headers=HEADERS, json=review)
        assert response.status_code == 200 and response.json()["session"]["state"] == "running"
        assert native.starts == 1
        assert (
            http.post(path + "/application-commands", headers=HEADERS, json=review).json()
            == response.json()
        )
        assert native.starts == 1
        current = http.get(path + "/applications", headers=HEADERS)
        assert current.status_code == 200 and len(current.json()["sessions"]) == 1
        assert all(
            secret not in current.text + response.text
            for secret in (SETUP, "broker_socket", "/etc/", "PRIVATE")
        )
    with app_env.other_db.transaction(app_env.other_context) as connection:
        assert (
            connection.execute(
                "SELECT * FROM command_results WHERE operation='remote_applications/v1'"
            ).fetchall()
            == []
        )


def test_lost_native_reply_retains_original_sql_review_and_status_never_submits_again(
    app_env, native_apps
):
    native, review, path = native_apps
    native.unknown = True
    with client_for(app_env) as http:
        missing = http.post(path + "/application-commands", headers=HEADERS, json=review)
        assert missing.status_code == 403 and "PRIVATE" not in missing.text and native.starts == 1
        with app_env.db.transaction(app_env.context) as connection:
            rows = connection.execute(
                "SELECT request_hash,result FROM command_results WHERE operation='remote_applications/v1'"
            ).fetchall()
        assert (
            len(rows) == 1
            and rows[0]["request_hash"] == content_hash(review)
            and rows[0]["result"] == {"review": review}
        )
        recovered = http.post(
            path + "/application-status",
            headers={k: v for k, v in HEADERS.items() if k != "X-Potbot-Setup-Token"},
            json=review,
        )
        assert (
            recovered.status_code == 200
            and recovered.json()["review"] == review
            and native.starts == 1
        )
        assert native.calls == ["apps.start", "apps.status"]


def test_current_target_revocation_refuses_launch_before_native_dispatch(app_env, native_apps):
    native, review, path = native_apps
    original = native.grant()
    revoked = replace(original, revision=3, revocation_generation=3, revoked=True)
    with admin_connection(app_env.admin_dsn, app_env.schema) as connection:
        install_control_grant(connection, revoked)
    with client_for(app_env) as http:
        response = http.post(path + "/application-commands", headers=HEADERS, json=review)
        assert response.status_code == 403
    assert native.calls == [] and native.starts == 0
    with app_env.db.transaction(app_env.context) as connection:
        assert (
            connection.execute(
                "SELECT * FROM command_results WHERE operation='remote_applications/v1'"
            ).fetchall()
            == []
        )
