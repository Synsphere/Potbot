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
from potbot.controller.reasoning_step_selection import WORKFLOW_STEP
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.serialization import content_hash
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
from tests.integration.test_verified_synthesis import COUNTS, _plan_for

__all__ = ["routed"]
pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("purpose", ["quality", "usage"])
def test_normal_jobs_sample_and_prefer_a_model_and_recipe(request, monkeypatch, purpose):
    name = "fixture-alternative"
    make_policy = provider.HostedPolicy

    def two_models(*, rules, **kwargs):
        return make_policy(rules=(*rules, replace(rules[0], model=name)), **kwargs)

    monkeypatch.setattr(provider, "HostedPolicy", two_models)
    rig = request.getfixturevalue("routed")
    service = RoutedReasoning(rig.env.db)
    base = _plan_for(rig, COUNTS)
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
        "context_profile": RESEARCH_SUBJECTS,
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
            assert complete(run)["state"] == "completed"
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
    accept(rig)
    blocked = _advance(rig, changed)
    assert (blocked["state"], blocked["error_code"]) == ("blocked", "route_unavailable")
    assert len(rig.requests) == 17 and len(final_requests) == 5
