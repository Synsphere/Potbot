"""Prove that ordinary jobs can change the next model and its evidence presentation."""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from potbot.controller.model_route_bindings import worker_admission_identity
from potbot.controller.reasoning_route_report import reasoning_routes
from potbot.controller.reasoning_step_selection import WORKFLOW_STEP, step_scope, workload_digest
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.evaluation.workflow_learning import WorkflowObservation, compare_workflows
from potbot.models.prompt_compiler import CHECKED_STEP_FEEDBACK
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT
from potbot.models.research_step import RESEARCH_EXCERPT, RESEARCH_FACTS, RESEARCH_SUBJECTS
from tests.integration import test_hosted_gateway as provider
from tests.integration.test_model_route_bindings import accept
from tests.integration.test_reasoning_step_feedback import _new_task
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


def _two_models(request, monkeypatch, profile=None):
    name = "fixture-alternative"
    make_policy = provider.HostedPolicy

    def two_models(*, rules, **kwargs):
        return make_policy(rules=(*rules, replace(rules[0], model=name)), **kwargs)

    monkeypatch.setattr(provider, "HostedPolicy", two_models)
    rig = request.getfixturevalue("routed")
    base = _plan_for(rig, COUNTS, context_profile=profile)
    step = base["stages"][2]
    original = step["policy_id"]
    alternative_id = uuid4()
    alt_request = deepcopy(step["request"])
    alt_request["selected_models"][0]["model"] = name
    with rig.env.db.transaction(rig.actor) as conn:
        conn.execute(
            "INSERT INTO model_catalog(workspace_id,id,canonical_model,role) VALUES (%s,%s,%s,'reasoning')",
            (rig.actor.workspace_id, uuid4(), name),
        )
    m = rig.routing.inspect(rig.actor, UUID(original))["manifest"]
    target = deepcopy(m["baseline"])
    target["executor"]["selected_models"] = alt_request["selected_models"]
    target["operation_id"] = next(
        v["id"]
        for v in rig.routing.workbench.catalogue.list(rig.actor)["items"]
        if v["reference"] == f"model:{name}"
    )
    target["runtime_identity_sha256"] = worker_admission_identity(
        target, {"policySha256": rig.policy.fingerprint}
    )
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": name,
        "role": "synthesizer",
        "variant": ROLE_SCHEMA_VARIANT,
        "output_contract": "json_object_v1",
        "context_profile": profile or RESEARCH_SUBJECTS,
    }
    rig.routing.create(
        rig.actor,
        alternative_id,
        reviewer_id=rig.reviewer.principal_id,
        role="reasoning",
        atomic_kind=m["atomic_kind"],
        baseline=target,
        candidate=target | {"runtime_identity_sha256": "8" * 64},
        prompt_contract_sha256=content_hash(recipe),
        evaluation_plan_sha256=m["evaluation_plan_sha256"],
    )
    rig.routing.configure_prompt(rig.actor, alternative_id, recipe)
    rig.policy_id = alternative_id
    accept(rig)
    rig.routing.transition(rig.actor, alternative_id, expected_epoch=1, stage="shadow")
    step["fallbacks"] = [{"policy_id": str(alternative_id), "request": alt_request}]
    return rig, base, name, alternative_id, target


@pytest.mark.parametrize("purpose", ["quality", "usage"])
def test_normal_jobs_sample_and_prefer_a_model_and_recipe(request, monkeypatch, purpose):
    rig, base, name, alternative_id, target = _two_models(request, monkeypatch)
    service = RoutedReasoning(rig.env.db)
    original = base["stages"][2]["policy_id"]
    workspace_step = {
        "schema": WORKFLOW_STEP,
        "workflow_revision": "a" * 64,
        "skill_revision": "b" * 64,
        "step_id": "venue-status",
    }

    def plan(i, *, revision="b" * 64):
        p = _new_task(rig, base)
        s = p["stages"][2]
        s["fallbacks"][0]["request"]["episode_id"] = s["request"]["episode_id"]
        p["answer_check"] = {
            "kind": "counts",
            "labels": ["ready", "held"],
            "values": ["ready"] * (i + 1) + ["held"],
        }
        p["workflow_step"] = workspace_step | {"skill_revision": revision}
        p["evidence"] = [
            {"schema": RESEARCH_FACTS, "facts": p["answer_check"]},
            {
                "schema": RESEARCH_EXCERPT,
                "id": "A",
                "subjects": ["ready"],
                "quote": f"Source for task {i} only.",
            },
        ]
        return p

    wire = provider.wire
    final_requests = []
    primary_correct = False

    def response():
        req = rig.requests[-1]
        packet = _fixture_packet(req)
        model = json.loads(req.content)["model"]
        if "critiques" in packet["context"]:
            facts = packet["context"]["answer_check"]
            observed = Counter(facts["values"]) if model == name or primary_correct else {}
            answer = {"counts": {label: observed.get(label, 0) for label in facts["labels"]}}
            final_requests.append((model, packet["evidence"]))
        elif "branches" in packet["context"]:
            answer = _critique(packet)
        else:
            answer = PROPOSALS
        return wire((json.dumps(answer),), usage=(6 if model == name else 12, 3)).replace(
            b"fixture-model", model.encode()
        )

    monkeypatch.setattr(provider, "wire", response)

    def complete(run):
        for role in ROLES:
            _queue_current_stage(rig, run, role)
            _worker(rig, "succeeded")
            result = _advance(rig, run)
        return result

    def choice(row):
        return row["model_choices"]["synthesizer"]

    if purpose == "usage":
        # A new skill revision with a reliable first choice can learn from naturally repeated tasks.
        primary_correct = True
        for i, expected_reason in (
            (9, "declared_order"),
            (10, "declared_order"),
            (9, "repeated_input_trial"),
            (10, "repeated_input_trial"),
            (11, "lower_reported_tokens"),
        ):
            run = uuid4()
            selected = choice(service.start(rig.actor, run, plan(i, revision="d" * 64)))
            assert selected["learning"]["reason"] == expected_reason, selected
            if expected_reason == "lower_reported_tokens":
                assert selected["selected_policy_id"] == str(alternative_id)
                assert selected["learning"]["usage_comparison"] == {
                    "matched_inputs": 2,
                    "metric": "provider_tokens",
                    "first_total": 30,
                    "selected_total": 18,
                }
            frozen = reasoning_routes(rig.env.db, rig.actor, run)
            assert frozen["workflow_step"]["skill_revision"] == "d" * 64
            final = frozen["stages"][2]
            assert final["reason"] == expected_reason
            if expected_reason == "lower_reported_tokens":
                assert final["usage_comparison"] == selected["learning"]["usage_comparison"]
            assert complete(run)["state"] == "completed"
            assert reasoning_routes(rig.env.db, rig.actor, run) == frozen
        assert len(rig.requests) == 15 and len(final_requests) == 5
        return

    for i in (1, 2):
        run = uuid4()
        initial = service.start(rig.actor, run, plan(i))
        assert choice(initial)["selected_policy_id"] == original
        assert complete(run)["error_code"] == "answer_check_failed"

    other = choice(service.start(rig.actor, uuid4(), plan(8, revision="c" * 64)))
    assert (
        other["selected_policy_id"] == original
        and other["learning"]["tasks"][original]["failed"] == 0
    )
    # Two new ordinary tasks contend for the same failure signal before either dispatches.
    trials = [(uuid4(), plan(i)) for i in (3, 4)]
    gate = Barrier(2)

    def start(item):
        gate.wait(timeout=20)
        return service.start(rig.actor, *item)

    with ThreadPoolExecutor(2) as executor:
        snapshots = list(executor.map(start, trials))
    winner = next(
        i
        for i, row in enumerate(snapshots)
        if choice(row)["learning"]["reason"] == "comparison_trial"
    )
    assert choice(snapshots[1 - winner])["learning"]["reason"] == "no_new_comparison"
    trial_run, trial_plan = trials[winner]
    assert service.start(rig.actor, trial_run, trial_plan) == snapshots[winner]
    assert choice(snapshots[winner])["selected_policy_id"] == str(alternative_id)
    assert complete(trial_run)["state"] == "completed"

    confirm = uuid4()
    assert (
        choice(service.start(rig.actor, confirm, plan(5)))["learning"]["reason"]
        == "comparison_trial"
    )
    assert complete(confirm)["state"] == "completed"
    chosen = uuid4()
    selected = choice(service.start(rig.actor, chosen, plan(6)))
    assert selected["selected_policy_id"] == str(alternative_id)
    assert selected["learning"]["reason"] == "verified_alternative"
    assert selected["learning"]["tasks"] == {
        original: {"passed": 0, "failed": 2},
        str(alternative_id): {"passed": 2, "failed": 0},
    }
    frozen = reasoning_routes(rig.env.db, rig.actor, chosen)
    assert frozen["workflow_step"]["step_id"] == "venue-status"
    assert "Source for task" not in json.dumps(frozen)
    assert [stage["role"] for stage in frozen["stages"]] == list(ROLES)
    assert [stage["selected"]["model"] for stage in frozen["stages"]] == [
        "fixture-model",
        "fixture-model",
        name,
    ]
    last = frozen["stages"][2]
    assert last["reason"] == "verified_alternative"
    assert last["selected"]["runtime_sha256"] == target["runtime_identity_sha256"]
    assert last["selected"]["comparable_tasks"] == {"passed": 2, "failed": 0}
    assert [alt["policy_id"] for alt in last["fallbacks"]] == [original]
    assert last["fallbacks"][0]["comparable_tasks"] == {"passed": 0, "failed": 2}
    with pytest.raises(ScopeDeniedError):
        reasoning_routes(rig.env.db, rig.reviewer, chosen)
    assert complete(chosen)["state"] == "completed"
    assert (
        len(rig.requests) == 15
        and [m for m, _ in final_requests] == ["fixture-model"] * 2 + [name] * 3
    )
    assert "most_frequent_labels" not in final_requests[0][1][0]["facts"]
    assert final_requests[-1][1][0]["facts"]["most_frequent_labels"] == ["ready"]
    assert final_requests[-1][1][1] == {
        "id": "A",
        "subjects": ["ready"],
        "quote": "Source for task 6 only.",
        "matching_subjects": ["ready"],
    }

    # A fresh independent review after start invalidates the saved choice before dispatch.
    changed = uuid4()
    assert choice(service.start(rig.actor, changed, plan(7)))["selected_policy_id"] == str(
        alternative_id
    )
    for role in ROLES[:2]:
        _queue_current_stage(rig, changed, role)
        _worker(rig, "succeeded")
        assert _advance(rig, changed)["state"] == "active"
    before_review = reasoning_routes(rig.env.db, rig.actor, changed)
    accept(rig)
    blocked = _advance(rig, changed)
    assert reasoning_routes(rig.env.db, rig.actor, changed) == before_review
    assert (blocked["state"], blocked["error_code"]) == ("blocked", "route_unavailable")
    assert len(rig.requests) == 17 and len(final_requests) == 5


def test_repeated_workflow_corrections_against_matched_controls(request, monkeypatch):
    rig, adaptive, alternative, _, _ = _two_models(request, monkeypatch, CHECKED_STEP_FEEDBACK)
    plans = {
        "no_memory": _plan_for(rig, COUNTS),
        "fixed_route": _plan_for(rig, COUNTS, context_profile=CHECKED_STEP_FEEDBACK),
        "adaptive": adaptive,
    }
    wire = provider.wire
    sent = []

    def response():
        req = rig.requests[-1]
        packet = _fixture_packet(req)
        model = json.loads(req.content)["model"]
        context = packet["context"]
        if "critiques" in context:
            check = context["answer_check"]
            focus = context.get("checked_step_focus")
            # First case is easy, cases 3 and 5 require a reminder. Later drift
            # defeats even the reminded primary. Inputs never identify the arm.
            size = check["values"].count("ready")
            correct = model == alternative or size == 1 or (size in (3, 5) and focus == "counts")
            counts = Counter(check["values"]) if correct else {}
            answer = {"counts": {label: counts.get(label, 0) for label in check["labels"]}}
            sent.append((model, focus))
        elif "branches" in context:
            answer = _critique(packet)
        else:
            answer = PROPOSALS
        return wire((json.dumps(answer),), usage=(6 if model == alternative else 12, 3)).replace(
            b"fixture-model", model.encode()
        )

    monkeypatch.setattr(provider, "wire", response)
    observations = {key: [] for key in plans}
    for arm, base in plans.items():
        for size in range(1, 11):
            plan = _new_task(rig, base)
            stage = plan["stages"][2]
            episode = stage["request"]["episode_id"]
            for fallback in stage.get("fallbacks", []):
                fallback["request"]["episode_id"] = episode
            plan["answer_check"] = {
                "kind": "counts",
                "labels": ["ready", "held"],
                "values": ["ready"] * size + ["held"],
            }
            plan["evidence"] = [{"schema": RESEARCH_FACTS, "facts": plan["answer_check"]}]
            plan["workflow_step"] = {
                "schema": WORKFLOW_STEP,
                "workflow_revision": "a" * 64,
                "skill_revision": "b" * 64,
                "step_id": "venue-status",
            }
            run = uuid4()
            service = RoutedReasoning(rig.env.db)
            frozen = service.start(rig.actor, run, plan)
            history = frozen["step_history"][2]
            if arm == "adaptive" and size >= 8:
                reason = frozen["model_choices"]["synthesizer"]["learning"]["reason"]
                assert reason == ("comparison_trial" if size < 10 else "verified_alternative")
            for role in ROLES:
                queued = _queue_current_stage(rig, run, role)
                _worker(rig, "succeeded")
                result = _advance(rig, run)
            model, focus = sent[-1]
            assert model == (alternative if arm == "adaptive" and size >= 8 else "fixture-model")
            assert focus == history["verification_focus"]
            if size <= 6:
                assert focus == ("counts" if arm != "no_memory" and size in (3, 5) else None)
            passed = result["benchmark_case"]["fact_passed"]
            assert (result["state"], result["error_code"]) == (
                ("completed", None) if passed else ("blocked", "answer_check_failed")
            )
            if passed:
                assert (
                    service.result(rig.actor, run)["semantic_correctness"]
                    == "verified_against_frozen_records"
                )
            with rig.env.db.transaction(rig.actor) as conn:
                # Match every charge, including the unsuccessful syntheses, to
                # actual provider reports. Estimated money is never a token count.
                usage = conn.execute(
                    """
                    SELECT CASE WHEN i.result->'usage'->>'origin'='provider_reported'
                        AND i.result->'usage'->'total_tokens'=u.amounts->'tokens'
                        THEN u.amounts->'tokens' END AS tokens
                    FROM hosted_invocations i JOIN budget_usage u
                      ON u.workspace_id=i.workspace_id AND u.reservation_id=i.reservation_id
                    WHERE u.workspace_id=%s AND u.episode_id=%s AND i.status='completed'
                    """,
                    (rig.actor.workspace_id, UUID(episode)),
                ).fetchall()
            assert len(usage) == 3 and all(row["tokens"] is not None for row in usage)
            observations[arm].append(
                WorkflowObservation(
                    episode=UUID(episode),
                    workload=workload_digest(plan),
                    scope=content_hash([step_scope(plan, i) for i in range(3)]),
                    decision=UUID(queued["decision_id"]),
                    previous_failure=UUID(history["last_graded_decision"]) if focus else None,
                    completed_stages=len(result["completed"]),
                    verdict=passed,
                    reported_tokens=tuple(row["tokens"] for row in usage),
                )
            )
            if arm == "adaptive" and size == 2:
                unrelated = _new_task(rig, plans["fixed_route"])
                unrelated["stages"][2]["policy_id"] = stage["policy_id"]
                unrelated["answer_check"] = USB
                other = service.start(rig.actor, uuid4(), unrelated)
                assert other["step_history"][2]["verification_focus"] is None

    report = compare_workflows(**observations)
    assert len(rig.requests) == 90 and len(sent) == 30
    assert report["arms"] == {
        "no_memory": {
            "attempted": 10,
            "verified": 1,
            "verified_corrections": 0,
            "reported_tokens": 450,
        },
        "fixed_route": {
            "attempted": 10,
            "verified": 3,
            "verified_corrections": 2,
            "reported_tokens": 450,
        },
        "adaptive": {
            "attempted": 10,
            "verified": 6,
            "verified_corrections": 2,
            "reported_tokens": 432,
        },
    }
    for control, gains in [("no_memory", 5), ("fixed_route", 3)]:
        assert report["adaptive_vs"][control] == {
            "gains": gains,
            "regressions": 0,
            "token_delta": 18,
            "resource_benefit": True,
        }
