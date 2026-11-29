"""PostgreSQL qualification for the scoped, lease-fenced revalidation worker."""

from __future__ import annotations

import json
from uuid import UUID

import pytest

import potbot.memory.workflow_revalidation as worker_module
from potbot.cli import main as potbot_cli
from potbot.domain.errors import ScopeDeniedError
from potbot.memory.workflow_applicability import (
    REVALIDATE,
    REVALIDATION_POLICY,
    WorkflowApplicabilityService,
)
from potbot.memory.workflow_revalidation import WorkflowRevalidationWorker
from potbot.persistence.database import provision_principal
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import Outbox, enqueue_job
from tests.integration.test_workflow_applicability import _approved, _coordinates
from tests.integration.test_workflow_memory_admission import _decide, _propose, _workflow
from tests.integration.test_workflow_memory_admission import rig as rig
from tests.unit.test_workflow_guards import PINS, guard

pytestmark = pytest.mark.postgres
TARGET = "installed"


@pytest.fixture
def scenario(rig, app_env):
    runtime, _, memory, _ = rig
    graph, done = _workflow(rig, "queued-revalidation")
    repo, _ = _coordinates(rig, done)
    item, revision = _approved(rig, graph, "qualified-workflow")
    actor, token = runtime.actor, runtime.token[0]
    service = WorkflowApplicabilityService(app_env.db, setup_token=lambda: token)
    service.bind(
        actor,
        item,
        revision,
        guard("dependency_guarded", "version/fixture", "1"),
        setup_token=token,
    )

    def observe(version, expected=None):
        facts = {} if version is None else {"version/fixture": version}
        return service.observe(
            actor,
            repo,
            TARGET,
            {"pins": PINS, "facts": facts},
            expected=expected,
            setup_token=token,
        )

    original = observe("1")
    before = service.applicability(actor, item, TARGET, assess=True)
    assert before["status"] == "applicable"
    pending = observe("2", original["observation_sha256"])
    [request] = pending["revalidation"]
    return runtime, memory, service, observe, pending, UUID(request["outbox_id"]), item, graph


def test_worker_cli_consumes_only_scoped_requests_and_reuses_latest_assessment(
    app_env,
    scenario,
    monkeypatch,
    capsys,
):
    from psycopg.conninfo import conninfo_to_dict

    runtime, memory, service, observe, changed, first_id, item, _ = scenario
    actor, token = runtime.actor, runtime.token[0]
    before = memory.head(actor, item)
    latest = observe(None, changed["observation_sha256"])
    [latest_request] = latest["revalidation"]
    latest_id = UUID(latest_request["outbox_id"])
    outbox = Outbox(app_env.db)
    fixture = outbox.publish(
        actor, key="unrelated-fixture", event_type="fixture_requested", details={}
    )
    monkeypatch.setattr(
        "potbot.persistence.worker_cli.resolve_postgres_dsn", lambda: app_env.db.dsn
    )
    monkeypatch.setattr(worker_module, "native_skill_setup_token", lambda: token)
    assert (
        potbot_cli(
            [
                "worker",
                "--workspace-id",
                str(actor.workspace_id),
                "--principal-id",
                str(actor.principal_id),
                "revalidate-once",
                "--worker-id",
                "real-cli",
            ]
        )
        == 0
    )
    first = json.loads(capsys.readouterr().out)["result"]
    assert first["job_id"] == str(first_id) and first["status"] == "completed"
    assert first["requested_generation"] == changed["generation"]
    assert first["assessed_generation"] == latest["generation"]
    assert first["outcome"] == "unknown_requires_check"

    worker = WorkflowRevalidationWorker(app_env.db, "next-worker", setup_token=lambda: token)
    second = worker.run_once(actor)
    assert second["job_id"] == str(latest_id) and second["status"] == "completed"
    assert second["cache_sha256"] == first["cache_sha256"]
    assert worker.run_once(actor) is None
    assert outbox.inspect(actor, UUID(fixture["job_id"]))["status"] == "pending"
    assert memory.head(actor, item) == before
    assert service.applicability(actor, item, TARGET)["cache_sha256"] == first["cache_sha256"]

    with app_env.db.transaction(actor) as conn:
        receipts = conn.execute(
            "SELECT id,causation_id,details FROM evidence_events "
            "WHERE event_type='workflow_memory_revalidation_completed'"
        ).fetchall()
        assert len(receipts) == 2
        assert (
            conn.execute("SELECT count(*) AS n FROM workflow_memory_assessments").fetchone()["n"]
            == 2
        )
    first_job = outbox.inspect(actor, first_id)
    assert first_job["completion_artifact_id"] is None
    assert str(first_job["completion_event_id"]) == first["completion_event_id"]
    assert any(
        r["id"] == first_job["completion_event_id"] and r["causation_id"] == first_job["event_id"]
        for r in receipts
    )

    peer_role = conninfo_to_dict(app_env.other_db.dsn)["user"]
    peer = provision_principal(app_env.admin_dsn, "potbot", peer_role, actor.workspace_id)
    peer_worker = WorkflowRevalidationWorker(
        app_env.other_db, "peer-worker", setup_token=lambda: token
    )
    assert peer_worker.run_once(peer) is None
    with app_env.other_db.transaction(peer) as conn:
        assert (
            conn.execute(
                "SELECT id FROM evidence_events WHERE event_type='workflow_memory_revalidation_completed'"
            ).fetchall()
            == []
        )
        assert (
            conn.execute("SELECT id FROM outbox_jobs WHERE job_type=%s", (REVALIDATE,)).fetchall()
            == []
        )


def _expire(app_env, actor, identity):
    with app_env.db.transaction(actor) as conn:
        conn.execute(
            "UPDATE outbox_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",
            (identity,),
        )


def test_expired_worker_rolls_back_assessment_and_replacement_completes(
    app_env, scenario, monkeypatch
):
    runtime, _, service, _, _, job_id, item, _ = scenario
    actor, token = runtime.actor, runtime.token[0]
    outbox = Outbox(app_env.db)
    locked = WorkflowRevalidationWorker(app_env.db, "vault-locked", setup_token=lambda: None)
    with pytest.raises(ScopeDeniedError, match="operator authority"):
        locked.run_once(actor)
    assert outbox.inspect(actor, job_id)["attempts"] == 0

    died = outbox.claim(actor, "stopped-worker", job_type=REVALIDATE)
    assert died.job_id == job_id
    _expire(app_env, actor, job_id)
    worker = WorkflowRevalidationWorker(app_env.db, "slow-worker", setup_token=lambda: token)
    original_complete = worker.outbox._complete

    def expire_during_completion(conn, context, lease, artifact_id, *, event_id):
        conn.execute(
            "UPDATE outbox_jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",
            (lease.job_id,),
        )
        return original_complete(conn, context, lease, artifact_id, event_id=event_id)

    monkeypatch.setattr(worker.outbox, "_complete", expire_during_completion)
    assert worker.run_once(actor) == {"job_id": str(job_id), "status": "lease_lost"}
    assert service.applicability(actor, item, TARGET)["reasons"] == [
        {"reason": "assessment_required"}
    ]
    with app_env.db.transaction(actor) as conn:
        assert (
            conn.execute(
                "SELECT id FROM evidence_events WHERE event_type='workflow_memory_revalidation_completed'"
            ).fetchall()
            == []
        )
        assert (
            conn.execute("SELECT count(*) AS n FROM workflow_memory_assessments").fetchone()["n"]
            == 1
        )

    _expire(app_env, actor, job_id)
    replacement = WorkflowRevalidationWorker(
        app_env.db, "replacement-worker", setup_token=lambda: token
    )
    result = replacement.run_once(actor)
    assert result["status"] == "completed" and result["outcome"] == "inapplicable"
    assert result["lease_generation"] == died.generation + 2
    assert service.applicability(actor, item, TARGET)["status"] == "inapplicable"
    assert replacement.run_once(actor) is None


def test_superseded_and_uncorroborated_requests_do_not_assess(app_env, rig, scenario):
    runtime, _, service, _, target_receipt, genuine, item, graph = scenario
    actor, token = runtime.actor, runtime.token[0]
    [requested] = target_receipt["revalidation"]
    proposal = _propose(
        rig, graph, key="qualified-workflow", expected_head=UUID(requested["revision_id"])
    )
    assert _decide(rig, proposal)["generation"] == 2
    details = {key: value for key, value in requested.items() if key != "outbox_id"}

    # This event has the right shape and principal. Its invented request id
    # never appears in the authenticated observation's revalidation list.
    with app_env.db.transaction(actor) as conn:
        event = append_event(
            conn,
            actor,
            "workflow_memory_revalidation_requested",
            producer_kind="human",
            producer_id=str(actor.principal_id),
            details=details,
        )
        forged = enqueue_job(
            conn,
            actor,
            job_key="unverified-request",
            job_type=REVALIDATE,
            event_id=event["id"],
            policy_version=REVALIDATION_POLICY,
        )

    worker = WorkflowRevalidationWorker(app_env.db, "verified-worker", setup_token=lambda: token)
    first = worker.run_once(actor)
    assert first["job_id"] == str(genuine) and first["outcome"] == "superseded_revision"
    assert "cache_sha256" not in first
    assert worker.run_once(actor) == {
        "job_id": str(forged["id"]),
        "status": "failed",
        "outcome": "invalid_request",
    }
    assert service.applicability(actor, item, TARGET)["reasons"] == [{"reason": "no_guard"}]
    with app_env.db.transaction(actor) as conn:
        assert (
            conn.execute("SELECT count(*) AS n FROM workflow_memory_assessments").fetchone()["n"]
            == 1
        )
