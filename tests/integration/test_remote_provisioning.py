"""Real PostgreSQL/HTTP authority and checkpoint recovery; SSH here is a fixture."""

import copy
import json
from dataclasses import asdict
from uuid import UUID, uuid4

import pytest

from potbot.controller.remote_provisioning import RemoteProvisioning
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_provisioning import OPERATION
from potbot.domain.serialization import content_hash
from potbot.tools.remote_provisioner import NativeProvisioner
from potbot.tools.remote_ssh import RemoteFailure
from tests.integration.test_live_controls import HEADERS, SETUP, client_for
from tests.integration.test_remote_workspaces import _owners
from tests.remote_provisioning_fixtures import (
    inspect_review,
    inspection_receipt,
    prepare_review,
    prepared_receipt,
)

pytestmark = pytest.mark.postgres
PATH = "/v1/ui/swarm/provisioning/requests"


class CacheFixture:
    def verified(self, pin):
        return {"pin": asdict(pin), "files": []}


class SSHFixture:
    def __init__(self):
        self.calls = []
        self.original = None
        self.phase = "prepared"
        self.interrupt = False

    def inspect(self, node, root):
        self.calls.append("inspect")
        return inspection_receipt({"input": {"node": node.to_dict(), "project_root": root}})

    def prepare(self, node, raw, *, mutate):
        packet = json.loads(raw)
        self.calls.append(packet)
        if self.interrupt:
            self.interrupt = False
            raise RemoteFailure("ssh_timeout", uncertain=True)
        receipt = prepared_receipt(self.original, attempt=packet["attemptId"], phase=self.phase)
        return {"ok": True, "nonce": packet["nonce"], "receipt": receipt}


def operator_for(environment, ssh=None):
    return NativeProvisioner(
        environment.admin_dsn,
        environment.schema,
        environment.context,
        SETUP,
        ssh or SSHFixture(),
        CacheFixture(),
    )


def inspected_request(environment, operator):
    accepted = inspect_review(environment.context)
    queued = RemoteProvisioning(environment.db).request(environment.context, accepted, SETUP)
    assert queued["state"] == "requested"
    inspected = operator.process(accepted["requestId"])
    assert inspected["state"] == "inspected"
    return inspected


def test_owner_setup_http_and_unprivileged_sql_cannot_forge_native_receipts(app_env):
    accepted = inspect_review(app_env.context)
    operations = RemoteProvisioning(app_env.db)
    with pytest.raises(ScopeDeniedError):
        operations.request(app_env.context, accepted, SETUP)
    _owners(app_env)
    http = client_for(app_env)
    with http:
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
                PATH, headers={**HEADERS, "Origin": "https://untrusted.invalid"}, json=accepted
            ).status_code
            == 403
        )
        first = http.post(PATH, headers=HEADERS, json=accepted)
        assert first.status_code == 202
        assert first.json()["state"] == "requested" and "proof" not in first.text
        assert http.post(PATH, headers=HEADERS, json=accepted).json() == first.json()
        changed = copy.deepcopy(accepted)
        changed["input"]["project_root"] += "-changed"
        assert http.post(PATH, headers=HEADERS, json=changed).status_code == 409
        assert http.get(PATH + "/" + accepted["requestId"], headers=HEADERS).json() == first.json()
        listing = http.get(PATH, headers=HEADERS).json()
        assert listing["requestIds"] == [accepted["requestId"]] and not listing["truncated"]
    with pytest.raises(ScopeDeniedError):
        RemoteProvisioning(app_env.other_db).read(app_env.other_context, accepted["requestId"])
    # The shared database boundary projects the PostgreSQL denial safely.
    with pytest.raises(ScopeDeniedError):
        with app_env.db.transaction(app_env.context) as connection:
            connection.execute(
                "INSERT INTO remote_provisioning_events(workspace_id,request_id,sequence,principal_id,command_id,review_sha256,state,reason) "
                "SELECT workspace_id,%s,1,principal_id,id,request_hash,'inspected','forged' FROM command_results WHERE operation=%s",
                (UUID(accepted["requestId"]), OPERATION),
            )
    result = operator_for(app_env).process(accepted["requestId"])
    assert result["state"] == "inspected" and result["receipt"]["authenticatedSSH"]
    assert not result["receipt"]["remoteRouteQualified"]
    with app_env.db.transaction(app_env.context) as connection:
        assert (
            connection.execute("SELECT count(*) AS n FROM remote_provisioning_events").fetchone()[
                "n"
            ]
            == 2
        )
        assert (
            connection.execute("SELECT count(*) AS n FROM remote_provisioning_attempts").fetchone()[
                "n"
            ]
            == 0
        )


def test_native_prepared_completion_is_idempotent_without_repeat_ssh_or_enrollment(app_env):
    _owners(app_env)
    ssh = SSHFixture()
    operator = operator_for(app_env, ssh)
    inspected = inspected_request(app_env, operator)
    accepted = prepare_review(inspected)
    ssh.original = accepted
    operations = RemoteProvisioning(app_env.db)
    operations.request(app_env.context, accepted, SETUP)
    result = operator.process(accepted["requestId"])
    assert result["state"] == "prepared"
    assert result["receipt"]["manifestSha256"] == accepted["manifestSha256"]
    assert not result["receipt"]["runtimeQualified"] and not result["receipt"]["servicesActivated"]
    calls = len(ssh.calls)
    assert operator_for(app_env, ssh).process(accepted["requestId"]) == result
    assert len(ssh.calls) == calls
    assert operations.request(app_env.context, accepted, SETUP) == result
    with app_env.db.transaction(app_env.context) as connection:
        attempt = connection.execute("SELECT * FROM remote_provisioning_attempts").fetchone()
        assert str(attempt["id"]) == result["receipt"]["attemptId"]
        assert not attempt["manifest"]["apply_available"]
        assert (
            connection.execute("SELECT count(*) AS n FROM native_workspace_deployments").fetchone()[
                "n"
            ]
            == 0
        )


def test_native_uncertain_apply_reconciles_and_resumes_the_original_attempt_only(app_env):
    _owners(app_env)
    ssh = SSHFixture()
    operator = operator_for(app_env, ssh)
    inspected = inspected_request(app_env, operator)
    original = prepare_review(inspected)
    ssh.original, ssh.interrupt = original, True
    operations = RemoteProvisioning(app_env.db)
    operations.request(app_env.context, original, SETUP)
    assert operator.process(original["requestId"])["state"] == "needs_reconciliation"
    reconcile = {
        "requestId": str(uuid4()),
        "action": "reconcile",
        "confirm": True,
        "sourceRequestId": original["requestId"],
        "sourceReviewSha256": content_hash(original),
    }
    operations.request(app_env.context, reconcile, SETUP)
    ssh.phase = "not_started"
    checked = operator.process(reconcile["requestId"])
    assert checked["receipt"]["phase"] == "not_started"
    assert ssh.calls[-1]["operation"] == "status"
    resume = {
        **reconcile,
        "requestId": str(uuid4()),
        "action": "resume",
        "checkpointSha256": checked["receipt"]["checkpointSha256"],
    }
    operations.request(app_env.context, resume, SETUP)
    # The native status call is separate from the explicit mutating continuation.
    first = len(ssh.calls)
    original_prepare = ssh.prepare

    def completed(node, packet, *, mutate):
        ssh.phase = "prepared" if mutate else "not_started"
        return original_prepare(node, packet, mutate=mutate)

    ssh.prepare = completed
    result = operator.process(resume["requestId"])
    assert result["state"] == "prepared"
    assert result["receipt"]["attemptId"] == checked["receipt"]["attemptId"]
    assert [call["operation"] for call in ssh.calls[first:] if isinstance(call, dict)] == [
        "status",
        "prepare",
    ]
    with app_env.db.transaction(app_env.context) as connection:
        assert (
            connection.execute("SELECT count(*) AS n FROM remote_provisioning_attempts").fetchone()[
                "n"
            ]
            == 1
        )


def test_invalid_native_setup_proof_is_blocked_without_ssh(app_env):
    from psycopg.types.json import Jsonb

    _owners(app_env)
    accepted = inspect_review(app_env.context)
    forged = {
        "schema": "potbot-remote-provisioning/v1",
        "workspaceId": str(app_env.context.workspace_id),
        "principalId": str(app_env.context.principal_id),
        "review": accepted,
        "proof": "0" * 64,
    }
    with app_env.db.transaction(app_env.context) as connection:
        connection.execute(
            "INSERT INTO command_results(workspace_id,id,operation,idempotency_key,request_hash,result,principal_id) VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (
                app_env.context.workspace_id,
                uuid4(),
                OPERATION,
                str(app_env.context.principal_id) + ":" + accepted["requestId"],
                content_hash(accepted),
                Jsonb(forged),
                app_env.context.principal_id,
            ),
        )
    ssh = SSHFixture()
    result = operator_for(app_env, ssh).process(accepted["requestId"])
    assert result["state"] == "blocked" and result["reason"] == "native_setup_proof_invalid"
    assert ssh.calls == []


def test_stale_inspection_or_changed_checkpoint_blocks_before_privileged_apply(app_env):
    _owners(app_env)
    ssh = SSHFixture()
    operator = operator_for(app_env, ssh)
    inspected = inspected_request(app_env, operator)
    accepted = prepare_review(inspected)
    accepted["inspectionSha256"] = "f" * 64
    with pytest.raises(RevisionConflictError):
        RemoteProvisioning(app_env.db).request(app_env.context, accepted, SETUP)
    assert ssh.calls == ["inspect"]
