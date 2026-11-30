"""Exercise cross-task feedback through the existing checked queue and independent grader."""

from __future__ import annotations

import json
from copy import deepcopy
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb

from potbot.controller.model_route_bindings import worker_admission_identity
from potbot.controller.routed_reasoning import RoutedReasoning, _plan
from potbot.domain.errors import (
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.serialization import content_hash
from potbot.models.prompt_compiler import CHECKED_STEP_FEEDBACK
from potbot.persistence.database import admin_connection, migrate
from potbot.persistence.schema import application_migrations
from scripts import postgres_qualification_fixture
from tests.integration import test_hosted_gateway as provider
from tests.integration.test_model_route_bindings import accept
from tests.integration.test_routed_reasoning import (
    PROPOSALS,
    ROLES,
    _advance,
    _critique,
    _fixture_packet,
    _queue_current_stage,
    _worker,
    routed,
)
from tests.integration.test_verified_synthesis import COUNTS, USB, _plan_for

__all__ = ["routed"]
pytestmark = pytest.mark.postgres


def _new_task(rig, base):
    task = rig.tasks.submit(
        rig.actor, rig.env.repository_id, provider.hosted_contract(), str(uuid4())
    )
    episode = UUID(task["task_id"])
    rig.tasks.start_generation(
        rig.actor,
        episode,
        task["update_token"],
        "step feedback fixture",
        idempotency_key=str(uuid4()),
    )
    plan = deepcopy(base)
    for stage in plan["stages"]:
        stage["request"]["episode_id"] = str(episode)
    return plan


def test_failure_updates_next_matching_task_and_verified_success_clears_focus(routed, monkeypatch):
    service = RoutedReasoning(routed.env.db)
    plan_a = _plan_for(routed, COUNTS, context_profile=CHECKED_STEP_FEEDBACK)
    plan_a["evidence"] = [{"private_fixture": "prior-only-doc-92"}]
    run_a = uuid4()
    wire = provider.wire
    sent = []

    def response():
        packet = _fixture_packet(routed.requests[-1])
        messages = json.loads(routed.requests[-1].content)["messages"]
        stage = len(sent) % 3
        sent.append((packet, messages))
        if stage == 0:
            text = PROPOSALS
        elif stage == 1:
            text = _critique(packet)
        else:
            # The second task has different labels, source records and answer.
            text = (
                {"counts": {"ready": 0, "held": 0, "blocked": 0}}
                if len(sent) == 3
                else {"counts": {"blue": 1, "green": 2}}
            )
        return wire((json.dumps(text),))

    monkeypatch.setattr(provider, "wire", response)

    def complete(run):
        for role in ROLES:
            stage = _queue_current_stage(routed, run, role)
            _worker(routed, "succeeded")
            final = _advance(routed, run)
        return stage, final

    a = service.start(routed.actor, run_a, plan_a)
    assert all(s["attempts"] == 0 for s in a["step_history"])
    # Development replay becomes available only after an independently graded response.
    from potbot.evaluation.agentic_model_bench import RoleSuite, rubric_score

    with pytest.raises(StateMismatchError):
        service.benchmark_case(routed.actor, run_a)
    _, failed = complete(run_a)
    suite = service.benchmark_case(routed.actor, run_a)
    (case,) = RoleSuite.from_dict(suite).cases
    assert case.split == "development" and case.expected is None
    assert "benchmark_case" not in a
    assert failed["benchmark_case"] == {"id": case.id, "split": "development", "fact_passed": False}
    from tests.integration import test_ui_checked_reasoning as operator

    with operator._client(routed) as client:
        path = f"/v1/ui/checked-reasoning/{run_a}/benchmark-case"
        assert operator._ok(client.get(path, headers=operator._headers(routed))) == suite
        assert (
            client.get(path, headers={"Authorization": f"Bearer {operator._OTHER}"}).status_code
            == 404
        )
    assert case.context == {"atomic_kind": "verify_workflow_output", "answer_check": COUNTS}
    assert "prior-only-doc-92" not in json.dumps(suite) and str(run_a) not in json.dumps(suite)
    assert rubric_score(case, '{"counts":{"ready":0,"held":0,"blocked":0}}') == 0
    with pytest.raises(ScopeDeniedError):
        RoutedReasoning(routed.env.other_db).benchmark_case(routed.reviewer, run_a)
    assert failed["error_code"] == "answer_check_failed"
    assert all("checked_step_focus" not in packet["context"] for packet, _ in sent)

    # A repeat in the same episode cannot supply cross-task evidence.
    same = service.start(routed.actor, uuid4(), plan_a)
    assert same["step_history"][2]["attempts"] == 0
    plan_b = _new_task(routed, plan_a)
    plan_b["evidence"] = []
    plan_b["answer_check"] = {
        "kind": "counts",
        "labels": ["blue", "green"],
        "values": ["green", "blue", "green"],
    }
    other_kind = service.start(routed.actor, uuid4(), plan_b | {"answer_check": USB})
    assert other_kind["step_history"][2]["attempts"] == 0
    run_b = uuid4()
    b = service.start(routed.actor, run_b, plan_b)
    last = b["step_history"][2]
    assert (last["tasks"], last["attempts"], last["fact_passes"], last["fact_failures"]) == (
        1,
        1,
        0,
        1,
    )
    assert (
        last["verification_focus"] == "counts"
        and last["last_graded_decision"] == failed["decision_id"]
    )
    assert [s["adopted"] for s in b["step_history"]] == [1, 1, 0]
    assert all(s["completed_workflows"] == 0 for s in b["step_history"])
    assert RoutedReasoning(routed.env.db).start(routed.actor, run_b, plan_b) == b
    with pytest.raises(ScopeDeniedError):
        RoutedReasoning(routed.env.other_db).inspect(routed.reviewer, run_b)
    with pytest.raises(RevisionConflictError):
        with routed.env.db.transaction(routed.actor) as conn:
            conn.execute(
                "UPDATE routed_reasoning_runs SET step_history=%s WHERE id=%s", (Jsonb([]), run_b)
            )
    final_stage, done = complete(run_b)
    assert done["state"] == "completed"
    (fresh,) = RoleSuite.from_dict(service.benchmark_case(routed.actor, run_b)).cases
    assert done["benchmark_case"] == {"id": fresh.id, "split": "development", "fact_passed": True}
    assert fresh.id != case.id and rubric_score(fresh, '{"counts":{"blue":1,"green":2}}') == 1
    assert service.benchmark_case(routed.actor, run_a) == suite
    assert (
        service.result(routed.actor, run_b)["semantic_correctness"]
        == "verified_against_frozen_records"
    )
    assert "prior-only-doc-92" not in json.dumps(sent[3:])
    assert all("checked_step_focus" not in packet["context"] for packet, _ in sent[3:5])
    packet, messages = sent[-1]
    assert packet["context"]["checked_step_focus"] == "counts"
    assert any("counts add up" in m["content"] for m in messages if m["role"] == "system")
    assert str(run_a) not in json.dumps(messages) and last[
        "last_graded_decision"
    ] not in json.dumps(messages)
    next_plan = _new_task(routed, plan_b)
    c = service.start(routed.actor, uuid4(), next_plan)["step_history"][2]
    assert (c["fact_failures"], c["fact_passes"], c["verification_focus"]) == (1, 1, None)
    assert c["last_graded_decision"] == final_stage["decision_id"]
    assert service.inspect(routed.actor, run_b)["step_history"] == b["step_history"]
    assert len(routed.requests) == 6


def test_explicit_fallback_is_pinned_and_never_replayed_after_dispatch(routed, monkeypatch):
    service = RoutedReasoning(routed.env.db)
    plan = deepcopy(routed.plan)
    stage = plan["stages"][0]
    backup = {"policy_id": stage["policy_id"], "request": deepcopy(stage["request"])}
    backup_id = UUID(backup["policy_id"])
    manifest = routed.routing.inspect(routed.actor, backup_id)["manifest"]
    preferred_model = "fixture-preferred"
    primary_id = uuid4()
    with routed.env.db.transaction(routed.actor) as conn:
        conn.execute(
            "INSERT INTO model_catalog(workspace_id,id,canonical_model,role) VALUES (%s,%s,%s,'reasoning')",
            (routed.actor.workspace_id, uuid4(), preferred_model),
        )
    request = deepcopy(stage["request"])
    request["selected_models"][0]["model"] = preferred_model
    target = deepcopy(manifest["baseline"])
    target["executor"]["selected_models"] = request["selected_models"]
    target["operation_id"] = next(
        entry["id"]
        for entry in routed.routing.workbench.catalogue.list(routed.actor)["items"]
        if entry["reference"] == f"model:{preferred_model}"
    )
    target["runtime_identity_sha256"] = worker_admission_identity(
        target, {"policySha256": routed.policy.fingerprint}
    )
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": preferred_model,
        "role": ROLES[0],
        "variant": "model_role",
        "output_contract": "json_object_v1",
    }
    routed.routing.create(
        routed.actor,
        primary_id,
        reviewer_id=routed.reviewer.principal_id,
        role="reasoning",
        atomic_kind=manifest["atomic_kind"],
        baseline=target,
        candidate=target | {"runtime_identity_sha256": "8" * 64},
        prompt_contract_sha256=content_hash(recipe),
        evaluation_plan_sha256=manifest["evaluation_plan_sha256"],
    )
    routed.routing.configure_prompt(routed.actor, primary_id, recipe)
    routed.policy_id = primary_id
    accept(routed)
    routed.routing.transition(routed.actor, primary_id, expected_epoch=1, stage="shadow")
    stage.update(policy_id=str(primary_id), request=request, fallbacks=[backup])
    # Only the second model has been used on a comparable earlier task.
    wire = provider.wire
    monkeypatch.setattr(provider, "wire", lambda: wire((json.dumps(PROPOSALS),)))
    warm = uuid4()
    service.start(routed.actor, warm, _new_task(routed, routed.plan))
    _queue_current_stage(routed, warm, ROLES[0])
    _worker(routed, "succeeded")
    assert _advance(routed, warm)["phase"] == ROLES[1]
    run_a = uuid4()
    initial = service.start(routed.actor, run_a, plan)
    assert initial["model_choices"][ROLES[0]]["selected_policy_id"] == str(primary_id)
    cold = initial["step_history"][0]
    assert cold["attempts"] == 0
    (alternate,) = cold["alternatives"]
    assert (alternate["policy_id"], alternate["attempts"], alternate["adopted"]) == (
        str(backup_id),
        1,
        1,
    )
    assert alternate["completed_workflows"] == 0
    routed.routing.transition(routed.actor, primary_id, expected_epoch=2, stage="blocked")
    assert service.start(routed.actor, run_a, plan) == initial
    assert _advance(routed, run_a)["state"] == "blocked"
    run_b = uuid4()
    selected = service.start(routed.actor, run_b, plan)
    opts = selected["model_choices"][ROLES[0]]
    assert (opts["selected_policy_id"], selected["step_history"][0]["model"]) == (
        str(backup_id),
        "fixture-model",
    )
    assert [c["status"] for c in opts["candidates"]] == ["held", "available"]
    with pytest.raises(StateMismatchError):
        service.start(routed.actor, run_b, routed.plan)
    with pytest.raises(InvalidInputError):
        changed = deepcopy(plan)
        changed["stages"][0]["fallbacks"][0]["request"]["input"]["max_output_tokens"] += 1
        service.start(routed.actor, uuid4(), changed)
    assert selected["step_history"][0]["adopted"] == 1
    assert selected["step_history"][0]["alternatives"][0]["attempts"] == 0
    queued = _queue_current_stage(routed, run_b, ROLES[0])
    decision = routed.routing.decision(routed.actor, UUID(queued["decision_id"]))
    assert decision["policy_id"] == str(backup_id)
    assert _worker(routed, "succeeded")["id"] == queued["job_id"]
    assert _advance(routed, run_b)["phase"] == ROLES[1]
    assert len(routed.requests) == 2
    assert all(
        json.loads(request.content)["model"] == "fixture-model" for request in routed.requests
    )


@pytest.mark.parametrize("lineage", ["main", "phase3-preview"])
def test_preexisting_run_retains_original_prompt_after_upgrade(lineage, monkeypatch, request):
    migrations = application_migrations(lineage=lineage)
    history = next(m for m in migrations if m.name == "reasoning_step_history_schema")
    prefix = tuple(m for m in migrations if m.version < history.version)
    assert any(m.name == "remote_connection_schema" for m in prefix)
    monkeypatch.setattr(
        postgres_qualification_fixture, "migrate", lambda dsn: migrate(dsn, migrations=prefix)
    )
    rig = request.getfixturevalue("routed")
    plan, episode, _ = _plan(rig.plan)
    run = uuid4()
    with rig.env.db.transaction(rig.actor) as conn:
        conn.execute(
            "INSERT INTO routed_reasoning_runs "
            "(workspace_id,id,principal_id,episode_id,contract_revision_id,plan,plan_sha256) "
            "SELECT e.workspace_id,%s,%s,e.id,e.active_contract_id,%s,%s FROM episodes e "
            "WHERE e.workspace_id=%s AND e.id=%s",
            (
                run,
                rig.actor.principal_id,
                Jsonb(plan),
                content_hash(plan),
                rig.actor.workspace_id,
                episode,
            ),
        )

    def revisions():
        with admin_connection(rig.env.admin_dsn, rig.env.schema) as conn:
            return conn.execute(
                "SELECT version,checksum,applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()

    before = revisions()
    versions = migrate(rig.env.admin_dsn)
    upgraded = revisions()
    assert history.version in versions and upgraded[: len(before)] == before
    assert migrate(rig.env.admin_dsn) == versions and revisions() == upgraded
    service = RoutedReasoning(rig.env.db)
    retained = service.start(rig.actor, run, rig.plan)
    assert "step_history" not in retained and "model_choices" not in retained
    assert service.inspect(rig.actor, run) == retained
    queued = _queue_current_stage(rig, run, ROLES[0])
    decision = rig.routing.decision(rig.actor, UUID(queued["decision_id"]))
    assert "checked_step_focus" not in decision["request"]["input"]["prompt"]
    assert len(service.start(rig.actor, uuid4(), rig.plan)["step_history"]) == 3
