"""Actual HTTP/PostgreSQL Connect protection; Syn observations are synthetic here."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller.remote_connections import RemoteConnections
from potbot.controller.remote_provisioning import RemoteProvisioning
from potbot.controller.remote_workspaces import (
    install_control_grant,
    install_workspace_owner,
    register_deployment,
    register_node,
)
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.remote_provisioning import registration
from potbot.domain.remote_workspaces import (
    NativeEnvironment,
    WorkspaceControlGrant,
    WorkspaceDeployment,
)
from potbot.domain.serialization import content_hash
from potbot.persistence.database import admin_connection, provision_workspace
from potbot.tools.remote_connector import NativeConnector
from potbot.tools.remote_planning import plan_from_value
from tests.integration.test_live_controls import HEADERS, SETUP, client_for
from tests.integration.test_remote_provisioning import inspected_request, operator_for
from tests.integration.test_remote_workspaces import _owners
from tests.remote_provisioning_fixtures import prepare_review
from tests.test_remote_connections_contracts import example

pytestmark = pytest.mark.postgres
PATH = "/v1/ui/swarm/connections/requests"


def prepared_connector(environment):
    _owners(environment)
    preparation = operator_for(environment)
    inspected = inspected_request(environment, preparation)
    selected = prepare_review(inspected)
    target = provision_workspace(
        environment.admin_dsn, environment.schema, "Synthetic native target"
    )
    selected["input"]["target_workspace_id"] = str(target)
    selected["manifestSha256"] = plan_from_value(selected["input"])["manifest_sha256"]
    preparation.ssh.original = selected
    RemoteProvisioning(environment.db).request(environment.context, selected, SETUP)
    prepared = preparation.process(selected["requestId"])
    assert prepared["state"] == "prepared"
    accepted = {
        "requestId": str(uuid4()),
        "action": "connect",
        "confirm": True,
        "prepareRequestId": prepared["requestId"],
        "prepareReviewSha256": prepared["reviewSha256"],
        "prepareReceiptSha256": prepared["receiptSha256"],
    }
    grant = WorkspaceControlGrant(
        uuid4(),
        target,
        environment.other_context.principal_id,
        environment.context.workspace_id,
        environment.context.principal_id,
        ("tool.execute", "workspace.inspect"),
        datetime.now(UTC) + timedelta(hours=1),
    )
    with admin_connection(environment.admin_dsn, environment.schema) as connection:
        connection.execute(
            "INSERT INTO workspace_memberships(workspace_id,principal_id) VALUES(%s,%s)",
            (target, environment.other_context.principal_id),
        )
        install_workspace_owner(connection, target, environment.other_context.principal_id)
        node = registration(selected["input"]["node"])
        register_node(
            connection,
            replace(
                node, workspace_id=target, owner_principal_id=environment.other_context.principal_id
            ),
        )
        runtime = NativeEnvironment(
            "ubuntu", "24.04", "x86_64", "cpython-3.12", "12" * 32, "34" * 32, "56" * 32
        )
        register_deployment(
            connection,
            WorkspaceDeployment(
                target,
                target,
                node.id,
                environment.other_context.principal_id,
                selected["input"]["project_root"],
                "potbot-w-" + target.hex[:16],
                runtime,
            ),
        )
        install_control_grant(connection, grant)
    value = {
        "node_id": selected["input"]["node"]["id"],
        "source_node_id": str(uuid4()),
        "target_workspace_id": str(target),
        "target_owner_principal_id": str(environment.other_context.principal_id),
        "grant_id": str(grant.id),
        "prepare_receipt_sha256": prepared["receiptSha256"],
        "manifest_sha256": selected["manifestSha256"],
        "environment_sha256": runtime.sha256,
        "operations": [],
    }
    context = environment.context
    record = example()[2]["receipt"]
    record.update(
        workspaceId=str(context.workspace_id),
        principalId=str(context.principal_id),
        nodeId=value["node_id"],
        targetWorkspaceId=value["target_workspace_id"],
        prepareReceiptSha256=prepared["receiptSha256"],
        environmentSha256=runtime.sha256,
    )

    class SyntheticSyn:
        last_proof = None

        def qualify(self, **_kwargs):
            now = datetime.now(UTC)
            record.update(
                observedAt=now.isoformat(), expiresAt=(now + timedelta(seconds=30)).isoformat()
            )
            self.last_proof = dict(record)
            return self.last_proof

        def call(self, method, params):
            if method == "authority.update":
                return SimpleNamespace(
                    result={
                        "revision": grant.revision,
                        "grantSha256": content_hash(grant.to_dict()),
                    }
                )
            assert (
                method == "workspace.inventory" and params["offset"] == 0 and params["limit"] == 4
            )
            return SimpleNamespace(
                result={
                    "schema": "potbot.remote-inventory/1",
                    "nodeId": value["node_id"],
                    "workspaceId": value["target_workspace_id"],
                    "items": [],
                    "total": 0,
                    "offset": 0,
                    "inventorySha256": content_hash([]),
                }
            )

    profile = SimpleNamespace(context=context, value=value, sha256="ac" * 32, route=SyntheticSyn)
    operator = NativeConnector(
        admin_dsn=environment.admin_dsn,
        schema=environment.schema,
        profile=profile,
        setup_token=SETUP,
    )
    return accepted, operator, grant


def test_connect_setup_origin_sql_forgery_and_distinct_target_owner(app_env):
    accepted, operator, grant = prepared_connector(app_env)
    with client_for(app_env) as http:
        assert (
            http.post(
                PATH,
                headers={k: v for k, v in HEADERS.items() if k != "X-Potbot-Setup-Token"},
                json=accepted,
            ).status_code
            == 403
        )
        assert (
            http.post(
                PATH, headers={**HEADERS, "Origin": "https://foreign.invalid"}, json=accepted
            ).status_code
            == 403
        )
        posted = http.post(PATH, headers=HEADERS, json=accepted)
        assert posted.status_code == 202 and posted.json()["state"] == "requested"
        assert "proof" not in posted.text and "setup_token" not in posted.text
        assert http.post(PATH, headers=HEADERS, json=accepted).json() == posted.json()
        assert operator.grant() == grant
        assert grant.issuer_principal_id != app_env.context.principal_id
        assert operator.process(accepted["requestId"])["state"] == "connected"
        current = http.get(PATH + "/" + accepted["requestId"], headers=HEADERS)
        assert current.status_code == 200 and current.json()["state"] == "connected"
        use = http.get(PATH + "/" + accepted["requestId"] + "/use", headers=HEADERS)
        assert use.status_code == 200 and use.json()["inventory"]["items"] == []
    with pytest.raises(ScopeDeniedError):
        with app_env.db.transaction(app_env.context) as connection:
            connection.execute(
                "INSERT INTO remote_connection_events SELECT * FROM remote_connection_events LIMIT 1"
            )
    with app_env.other_db.transaction(app_env.other_context) as connection:
        assert connection.execute("SELECT * FROM remote_connection_events").fetchall() == []
        assert connection.execute("SELECT * FROM remote_connection_inventory").fetchall() == []
    with pytest.raises(ScopeDeniedError):
        RemoteConnections(app_env.other_db).read(app_env.other_context, accepted["requestId"])


def test_connect_revoke_and_disconnect_do_not_claim_a_fresh_route(app_env):
    accepted, operator, grant = prepared_connector(app_env)
    operations = RemoteConnections(app_env.db)
    operations.request(app_env.context, accepted, SETUP)
    assert operator.process(accepted["requestId"])["state"] == "connected"
    revoked = replace(grant, revoked=True, revision=2, revocation_generation=2)
    with admin_connection(app_env.admin_dsn, app_env.schema) as connection:
        install_control_grant(connection, revoked)
    state = operator.process(accepted["requestId"])
    assert state["state"] == "revoked" and state["receipt"] is None
    assert operator.owner.route is None
    detached = {**accepted, "requestId": str(uuid4()), "action": "disconnect"}
    operations.request(app_env.context, detached, SETUP)
    assert operator.process(detached["requestId"])["state"] == "disconnected"
    with client_for(app_env) as http:
        assert (
            http.get(PATH + "/" + detached["requestId"] + "/use", headers=HEADERS).status_code
            == 403
        )


@pytest.mark.parametrize("supplied", [None, "ü" * 64, {}, "00" * 32])
def test_untrusted_connect_setup_proof_is_classified_without_native_work(app_env, supplied):
    accepted, operator, _grant = prepared_connector(app_env)
    row = {
        "principal_id": app_env.context.principal_id,
        "idempotency_key": str(app_env.context.principal_id) + ":" + accepted["requestId"],
        "result": {
            "workspaceId": str(app_env.context.workspace_id),
            "principalId": str(app_env.context.principal_id),
            "review": accepted,
            "proof": supplied,
        },
    }
    with pytest.raises(ScopeDeniedError):
        operator.authenticate(row)


@pytest.mark.parametrize("outcome", ["services_started", "enrollment_required", "lost-reply"])
def test_explicit_activation_retains_intent_before_ssh_and_never_replays_unknown_start(
    app_env, outcome
):
    from potbot.controller.remote_connections import latest_event

    accepted, operator, _grant = prepared_connector(app_env)
    operator.profile.value["target_services_sha256"] = "bd" * 32
    calls = []

    def start(profile, source):
        assert profile is operator.profile
        assert content_hash(source["receipt"]) == accepted["prepareReceiptSha256"]
        with operator.transaction() as connection:
            retained = latest_event(connection, app_env.context, accepted["requestId"])
            assert retained["state"] == "activating"
        calls.append(accepted["requestId"])
        if outcome == "lost-reply":
            raise OSError("PRIVATE uncertain native service launch")
        return outcome

    operator.activation = SimpleNamespace(start=start)
    RemoteConnections(app_env.db).request(app_env.context, accepted, SETUP)
    state = operator.process(accepted["requestId"])
    expected = {
        "services_started": "connected",
        "enrollment_required": "awaiting_unlock",
        "lost-reply": "needs_reconciliation",
    }[outcome]
    assert state["state"] == expected and "PRIVATE" not in str(state)
    operator.process(accepted["requestId"])
    assert calls == [accepted["requestId"]]
