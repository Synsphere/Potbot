"""Real PostgreSQL and signed native-job fixtures for workflow memory admission."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest

from potbot.cogs.contracts import CogSignature, TypedCogValue
from potbot.controller.atomic_graph_runtime import AtomicGraphService, AtomicLaunchBinding
from potbot.controller.atomic_scheduler import AtomicAdmissionPlanner, ProposedLeaf, RegisteredLeaf
from potbot.controller.atomic_tasks import AtomicOperation, TaskGraph
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError, StateMismatchError
from potbot.domain.syn import SynRef
from potbot.memory.workflow_admission import NOTICE, WorkflowMemoryService
from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend
from potbot.persistence.database import Database, migrate, provision_principal, provision_workspace
from potbot.persistence.outbox import FixtureWorker, Outbox
from potbot.persistence.schema import application_migrations
from potbot.workspace_sandbox import load_workspace_sandbox
from tests.integration.test_task_execution import checked, selected_native

pytestmark = pytest.mark.postgres
SUBJECT = "syn://cog/fixture"


@pytest.fixture
def rig(app_env, tmp_path, monkeypatch):
    runtime = selected_native(app_env, tmp_path, monkeypatch)
    service = AtomicGraphService(app_env.db, artifacts=runtime.artifacts)
    memory = WorkflowMemoryService(
        app_env.db, artifacts=runtime.artifacts, setup_token=lambda: runtime.token[0]
    )
    with app_env.db.transaction(runtime.actor) as connection:
        snapshot = connection.execute(
            "SELECT s.id FROM syn_snapshots s JOIN syn_namespaces n "
            "ON n.workspace_id=s.workspace_id AND n.id=s.namespace_id WHERE n.name=%s",
            ("selected-native",),
        ).fetchone()["id"]
    return runtime, service, memory, snapshot


def _workflow(rig, key, *, accepted=True):
    value, service, _, _ = rig
    name = "read_artifact_range"
    graph = TaskGraph("Read an independently checked fixture value")
    registry = {
        name: RegisteredLeaf(
            AtomicOperation(name, "execution", 8192, 1000),
            CogSignature(
                SynRef(SUBJECT),
                "syn://type/potbot-atomic-cog",
                "syn://type/in",
                "syn://type/out",
                "potbot.cogs.execution.atomic",
                1,
            ),
        )
    }
    planner = AtomicAdmissionPlanner(graph, registry)
    request = value.spec["input"]
    planner.admit(
        (ProposedLeaf("root", name, TypedCogValue(request["type_ref"], request["value"])),)
    )
    value.acceptance["assertions"][0]["value"] = accepted
    check = checked(value, key=f"memory-check-{key}")
    graph_id = uuid4()
    service.admit(
        value.actor,
        graph_id,
        planner,
        {
            "root": AtomicLaunchBinding(
                check["operationId"], UUID(check["job"]["id"]), check["binding"]["request"]
            )
        },
    )
    [launch] = service.launch_ready(value.actor, graph_id, setup_token=value.token[0])
    done = value.runner.run_once(value.actor, f"memory-worker-{key}")
    assert done["id"] == launch["job"]["id"] and done["state"] == "succeeded", done
    return graph_id, done


def _propose(
    rig, graph_id, *, key="inspect-artifacts", expected_head=None, digest=None, ref=SUBJECT
):
    value, service, memory, snapshot = rig
    if digest is None:
        digest = service.review_reuse(value.actor, graph_id)["review_sha256"]
    return memory.propose(
        value.actor, snapshot, ref, key, graph_id, digest, expected_head, setup_token=value.token[0]
    )


def _decide(rig, proposal, *, approve=True, token=None, digest=None):
    value, _, memory, _ = rig
    return memory.decide(
        value.actor,
        UUID(proposal["revision_id"]),
        digest or proposal["proposal_sha256"],
        approve=approve,
        setup_token=token if token is not None else value.token[0],
    )


def test_verified_workflow_requires_exact_operator_decision_and_keeps_outbox_private(app_env, rig):
    from psycopg.conninfo import conninfo_to_dict

    value, _, memory, _ = rig
    graph_id, _ = _workflow(rig, "verified")
    with pytest.raises(RevisionConflictError, match="reviewed evidence"):
        _propose(rig, graph_id, digest="0" * 64)
    proposal = _propose(rig, graph_id)
    revision, item = UUID(proposal["revision_id"]), UUID(proposal["item_id"])
    reopened = WorkflowMemoryService(
        app_env.db, artifacts=value.artifacts, setup_token=lambda: value.token[0]
    )
    assert reopened.inspect(value.actor, revision) == {"proposal": proposal, "decision": None}
    assert reopened.head(value.actor, item)["head"] is None
    with pytest.raises(ScopeDeniedError, match="operator authority"):
        _decide(rig, proposal, token="x" * 32)
    with pytest.raises(ScopeDeniedError, match="operator authority"):
        _decide(rig, proposal, token="é" * len(value.token[0]))
    with pytest.raises(RevisionConflictError, match="exact retained proposal"):
        _decide(rig, proposal, digest="0" * 64)
    decision = _decide(rig, proposal)
    assert decision["decision"] == "accepted" and decision["generation"] == 1
    assert _decide(rig, proposal) == decision
    assert reopened.head(value.actor, item)["head"] == {"proposal": proposal, "decision": decision}
    assert proposal["ember"]["visibility"] == "private"
    with app_env.db.transaction(value.actor) as connection:
        notice = connection.execute(
            "SELECT id,event_id,status FROM outbox_jobs WHERE workspace_id=%s AND job_type=%s",
            (value.actor.workspace_id, NOTICE),
        ).fetchall()
        assert len(notice) == 1
        assert str(notice[0]["id"]) == decision["outbox_id"] and notice[0]["status"] == "pending"
    assert (
        FixtureWorker(Outbox(app_env.db), value.artifacts, "fixture").run_once(value.actor) is None
    )

    second_role = conninfo_to_dict(app_env.other_db.dsn)["user"]
    other = provision_principal(app_env.admin_dsn, "potbot", second_role, value.actor.workspace_id)
    other_memory = WorkflowMemoryService(app_env.other_db, setup_token=lambda: value.token[0])
    with pytest.raises(ScopeDeniedError):
        other_memory.inspect(other, revision)
    with app_env.other_db.transaction(other) as connection:
        assert (
            connection.execute("SELECT id FROM outbox_jobs WHERE job_type=%s", (NOTICE,)).fetchall()
            == []
        )
        assert (
            connection.execute(
                "SELECT id FROM evidence_events WHERE event_type='workflow_memory_admitted'"
            ).fetchall()
            == []
        )


def test_successful_job_that_fails_its_assertions_cannot_be_proposed(rig):
    value, _, _, _ = rig
    graph_id, _ = _workflow(rig, "failed-oracle", accepted=False)
    with pytest.raises(StateMismatchError, match="passing independent result verification"):
        _propose(rig, graph_id, digest="a" * 64)
    with value.env.db.transaction(value.actor) as connection:
        assert connection.execute("SELECT count(*) AS n FROM memory_revisions").fetchone()["n"] == 0
        assert (
            connection.execute("SELECT count(*) AS n FROM memory_admissions").fetchone()["n"] == 0
        )


def test_reviewed_artifact_must_still_verify_at_approval(rig):
    value, _, memory, _ = rig
    graph_id, done = _workflow(rig, "missing-artifact")
    proposal = _propose(rig, graph_id)
    artifact = value.service.result(value.actor, value.selection_id, UUID(done["id"]))["result"][
        "artifact"
    ]
    root = load_workspace_sandbox(value.env.db, value.actor).path("artifacts")
    metadata = ArtifactStore(value.env.db, LocalArtifactBackend(root)).metadata(
        value.actor, UUID(artifact["id"])
    )
    (root / metadata["locator"]).unlink()
    with pytest.raises(StateMismatchError, match="passing independent result verification"):
        _decide(rig, proposal)
    assert memory.inspect(value.actor, UUID(proposal["revision_id"]))["decision"] is None
    assert memory.head(value.actor, UUID(proposal["item_id"]))["head"] is None


def test_competing_operator_decisions_advance_one_head_and_rejection_keeps_history(rig):
    value, _, memory, _ = rig
    first_graph, _ = _workflow(rig, "first")
    other_graph, _ = _workflow(rig, "other")
    first = _propose(rig, first_graph)
    other = _propose(rig, other_graph)
    assert first["item_id"] == other["item_id"]
    assert first["revision_id"] != other["revision_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda candidate: _decide(rig, candidate), (first, other)))
    assert {row["decision"] for row in results} == {"accepted", "conflict"}
    winner = next(row for row in results if row["decision"] == "accepted")
    expected = UUID(winner["revision_id"])
    candidate = _propose(rig, first_graph, expected_head=expected)
    assert _decide(rig, candidate, approve=False)["decision"] == "rejected"
    with pytest.raises(RevisionConflictError, match="already recorded"):
        _decide(rig, candidate)
    assert memory.head(value.actor, UUID(first["item_id"]))["head"]["decision"] == winner
    successor = _propose(rig, other_graph, expected_head=expected)
    assert successor["revision_id"] != candidate["revision_id"]
    accepted = _decide(rig, successor)
    assert accepted["decision"] == "accepted" and accepted["generation"] == 2
    assert accepted["observed_head"] == winner["revision_id"]


def test_direct_sql_decision_without_native_proof_cannot_be_read_as_accepted(rig):
    value, _, memory, _ = rig
    graph_id, _ = _workflow(rig, "proof")
    proposal = _propose(rig, graph_id)
    accepted = _decide(rig, proposal)
    predecessor = UUID(proposal["revision_id"])
    next_proposal = _propose(rig, graph_id, expected_head=predecessor)
    with value.env.db.transaction(value.actor) as connection:
        connection.execute(
            "INSERT INTO memory_admissions(workspace_id,principal_id,item_id,revision_id,observed_head,"
            "decision,generation,event_id,outbox_id,proposal_sha256,proof_mac) "
            "VALUES(%s,%s,%s,%s,%s,'accepted',2,%s,%s,%s,%s)",
            (
                value.actor.workspace_id,
                value.actor.principal_id,
                UUID(proposal["item_id"]),
                UUID(next_proposal["revision_id"]),
                predecessor,
                UUID(accepted["event_id"]),
                UUID(accepted["outbox_id"]),
                next_proposal["proposal_sha256"],
                "0" * 64,
            ),
        )
    with pytest.raises(StateMismatchError, match="decision verification failed"):
        memory.head(value.actor, UUID(proposal["item_id"]))


def test_workflow_memory_migration_preserves_existing_events_and_outbox(app_env):
    from psycopg.conninfo import conninfo_to_dict

    schema = "workflow_memory_upgrade"
    migrations = application_migrations()
    version = next(m.version for m in migrations if m.name == "workflow_memory_schema")
    assert migrate(app_env.admin_dsn, schema, migrations[: version - 1])[-1] == version - 1
    workspace = provision_workspace(app_env.admin_dsn, schema, "pre-memory workspace")
    role = conninfo_to_dict(app_env.db.dsn)["user"]
    actor = provision_principal(app_env.admin_dsn, schema, role, workspace)
    application = Database(app_env.db.dsn, schema=schema)
    outbox = Outbox(application)
    notice = outbox.publish(actor, key="pre-memory", event_type="fixture_notice", details={})
    job_id = UUID(notice["job_id"])
    before = outbox.inspect(actor, job_id)

    assert version in migrate(app_env.admin_dsn, schema)
    assert outbox.inspect(actor, job_id) == before
    with application.transaction(actor) as connection:
        assert (
            connection.execute(
                "SELECT event_type FROM evidence_events WHERE id=%s", (UUID(notice["event_id"]),)
            ).fetchone()["event_type"]
            == "fixture_notice"
        )
        assert (
            connection.execute("SELECT count(*) AS count FROM memory_admissions").fetchone()[
                "count"
            ]
            == 0
        )
