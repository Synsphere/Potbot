"""SI05: real signed workflow and PostgreSQL gates, with a synthetic hosted transport."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from potbot.controller.model_route_canaries import ModelRouteCanaries
from potbot.controller.operation_checks import runner_checks
from potbot.controller.workflow_routes import WorkflowRoute
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError, StateMismatchError
from potbot.memory.workflow_applicability import WorkflowApplicabilityService
from potbot.memory.workflow_validity import WorkflowValidity
from potbot.workspace_sandbox import load_workspace_sandbox
from tests.integration import test_hosted_gateway as mock
from tests.integration.test_model_route_canaries import pair as pair
from tests.integration.test_model_route_canaries import queue, review, selected_keys
from tests.integration.test_model_route_outcomes import review as judge
from tests.integration.test_model_route_outcomes import services
from tests.integration.test_operation_checks import TOKEN
from tests.integration.test_workflow_memory_admission import _decide, _propose, _workflow
from tests.integration.test_workflow_memory_admission import rig as rig
from tests.unit.test_model_route_bindings import facts
from tests.unit.test_workflow_guards import PINS, guard

pytestmark = pytest.mark.postgres


@pytest.fixture
def trial(pair, request, monkeypatch):
    # Finish catalogue changes before signing the selected native workflow.
    pair.workflow_rig = request.getfixturevalue("rig")
    value, _, _, _ = pair.workflow_rig
    graph, done = _workflow(pair.workflow_rig, "workflow-route")
    proposal = _propose(pair.workflow_rig, graph, validity=WorkflowValidity("open", "open"))
    _decide(pair.workflow_rig, proposal)
    item, revision = UUID(proposal["item_id"]), UUID(proposal["revision_id"])
    r = pair
    original = mock.wire
    monkeypatch.setattr(mock, "wire", lambda: original(('{"answer":42}',)))
    monkeypatch.setattr(
        "potbot.controller.workflow_routes.native_skill_setup_token", lambda: value.token[0]
    )
    r.graph, r.done, r.native = graph, done, value
    r.jobs.task_execution_artifacts = value.artifacts
    r.canaries = ModelRouteCanaries(r.env.db, artifacts=value.artifacts)
    r.source = WorkflowApplicabilityService(r.env.db, setup_token=lambda: value.token[0])
    r.source.bind(
        r.actor,
        item,
        revision,
        guard("dependency_guarded", "version/potbot", "1"),
        setup_token=TOKEN,
    )
    r.manifest = {"pins": PINS, "facts": {"version/potbot": "1"}}
    r.generation = None
    observe(r, r.manifest)
    assessment = r.source.applicability(r.actor, item, "installed", assess=True)
    assert assessment["status"] == "applicable"
    review(r, 1)
    r.routing.transition(r.actor, r.ids[1], expected_epoch=1, stage="shadow")
    base, candidate = [r.routing.inspect(r.actor, key) for key in r.ids]
    r.workflow = WorkflowRoute(
        item_id=item,
        revision_id=revision,
        target="installed",
        assessment_sha256=assessment["cache_sha256"],
        step_id="root",
        baseline_epoch=base["epoch"],
        candidate_epoch=candidate["epoch"],
        baseline_review_id=UUID(base["baseline_review_id"]),
        candidate_review_id=UUID(candidate["baseline_review_id"]),
        evaluator_revision="independent-fixture/v1",
        max_promoted_allocations=2,
    )
    r.options = dict(
        baseline_id=r.ids[0],
        candidate_id=r.ids[1],
        sample_bps=1000,
        max_candidate_allocations=1,
        valid_until=r.review_until - timedelta(minutes=5),
    )
    return r


def observe(r, manifest):
    r.generation = r.source.observe(
        r.actor,
        r.env.repository_id,
        "installed",
        manifest,
        expected=r.generation,
        setup_token=TOKEN,
    )["observation_sha256"]


def start(r, workflow, token=TOKEN):
    return r.canaries.start(r.actor, r.canary_id, workflow=workflow, setup_token=token, **r.options)


def allocate(r, key, step="root"):
    return r.canaries.allocate(
        r.actor,
        r.canary_id,
        key,
        step_id=step,
        baseline_request=r.request[0],
        candidate_request=r.request[1],
        facts=facts(),
    )


def status(r):
    return r.canaries.inspect_workflow(r.actor, r.canary_id)


def promote(r, digest):
    return r.canaries.promote(
        r.actor, r.canary_id, expected_binding_sha256=digest, setup_token=TOKEN
    )


def complete_and_share(r, choice):
    queued = queue(r, choice)
    result = r.runner.run_once(r.actor, "workflow-worker")
    assert result["id"] == queued["id"] and result["state"] == "succeeded", result
    owner, reviewer = services(r)
    decision = UUID(choice["id"])
    outcome = owner.capture(r.actor, decision)
    owner.share(r.actor, decision, expected_outcome_sha256=outcome["sha256"])
    return reviewer, decision


def ready(r, choice):
    queue(r, choice)
    lease = r.jobs.claim(r.actor, "ready-worker")
    assert lease is not None
    runner_checks(r.runner).revalidate(r.actor, lease)
    return lease


def test_binding_is_atomic_owner_scoped_and_cannot_be_rebound(trial):
    r = trial
    with pytest.raises(ScopeDeniedError):
        start(r, r.workflow, "x" * 32)
    for change in (
        {"candidate_epoch": 1},
        {"baseline_review_id": uuid4()},
        {"revision_id": uuid4()},
        {"step_id": "other"},
        {"assessment_sha256": "0" * 64},
    ):
        with pytest.raises(StateMismatchError):
            start(r, replace(r.workflow, **change))
    with r.env.db.transaction(r.actor) as conn:
        for table in ("model_route_canaries", "workflow_route_bindings"):
            assert conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0
    original = start(r, r.workflow)
    assert start(r, r.workflow) == original
    for mismatch in (None, replace(r.workflow, max_promoted_allocations=7)):
        with pytest.raises(StateMismatchError):
            start(r, mismatch)
    with pytest.raises(ScopeDeniedError):
        ModelRouteCanaries(r.env.other_db).inspect_workflow(r.reviewer, r.canary_id)
    for step in (None, "other"):
        with pytest.raises(StateMismatchError):
            allocate(r, "missing", step)
    assert status(r)["candidate_allocations"] == 0
    assert "proof_mac" not in str(status(r)) and "version/potbot" not in str(status(r))
    review(r, 1, accepted=False)
    assert status(r)["state"] == "stale"
    assert allocate(r, selected_keys(r, 1)[0])["selected"] == "baseline"
    assert not r.requests


def test_promotion_requires_a_full_reviewed_trial_and_survives_restart_without_rearming(trial):
    r = trial
    digest = start(r, r.workflow)["binding_sha256"]
    assert status(r)["state"] == "canary"
    with pytest.raises(StateMismatchError, match="exact workflow binding"):
        promote(r, "0" * 64)
    with pytest.raises(StateMismatchError, match="reviewed sample"):
        promote(r, digest)
    key = selected_keys(r, 1)[0]
    choice = allocate(r, key)
    assert choice["selected"] == "candidate"
    reviewer, decision = complete_and_share(r, choice)
    assert status(r)["state"] == "exhausted"
    with pytest.raises(StateMismatchError, match="reviewed sample"):
        promote(r, digest)
    judge(reviewer, r, decision, "acceptable")
    assert allocate(r, "unpromoted")["selected"] == "baseline"
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda _: promote(r, digest), range(2))
    assert a == b
    r.canaries = ModelRouteCanaries(r.env.db, artifacts=r.native.artifacts)
    assert status(r)["state"] == "promoted"
    assert status(r)["promotion_sha256"] == a["promotion_sha256"]
    assert allocate(r, key)["id"] == str(decision)
    with ThreadPoolExecutor(max_workers=3) as pool:
        choices = list(pool.map(lambda i: allocate(r, f"promoted-{i}"), range(3)))
    candidates = [d for d in choices if d["selected"] == "candidate"]
    assert len(candidates) == 2 and status(r)["state"] == "exhausted"
    lease = ready(r, candidates[0])
    r.canaries.rollback(r.actor, r.canary_id)
    assert promote(r, digest) == a
    assert status(r)["state"] == "rolled_back"
    with pytest.raises(StateMismatchError):
        r.jobs.mark_dispatched(r.actor, lease)
    assert r.jobs.inspect(r.actor, lease.job_id)["dispatched_at"] is None
    assert allocate(r, "post-rollback")["selected"] == "baseline" and len(r.requests) == 1


def test_reverted_pin_cannot_revive_prechecked_candidate(trial):
    r = trial
    r.options["max_candidate_allocations"] = 2
    start(r, r.workflow)
    observe(r, {**r.manifest, "facts": {**r.manifest["facts"], "environment/os": "linux"}})
    key, another = selected_keys(r, 2)
    lease = ready(r, allocate(r, key))
    observe(r, {**r.manifest, "pins": {**PINS, "state": "f" * 64}})
    observe(r, r.manifest)
    assert (
        r.source.applicability(r.actor, r.workflow.item_id, "installed")["status"] == "applicable"
    )
    assert status(r)["state"] == "stale"
    with pytest.raises(StateMismatchError):
        r.jobs.mark_dispatched(r.actor, lease)
    assert r.jobs.inspect(r.actor, lease.job_id)["dispatched_at"] is None
    assert allocate(r, another)["selected"] == "baseline" and not r.requests


def test_superseding_memory_fences_decision_and_fresh_allocations(trial):
    r = trial
    rig = r.workflow_rig
    r.options["max_candidate_allocations"] = 2
    start(r, r.workflow)
    first, second = selected_keys(r, 2)
    choice = allocate(r, first)
    next_proposal = _propose(
        rig,
        r.graph,
        expected_head=r.workflow.revision_id,
        validity=WorkflowValidity("open", "open"),
    )
    _decide(rig, next_proposal)
    assert status(r)["state"] == "stale"
    with pytest.raises(RevisionConflictError):
        r.routing.check(r.actor, UUID(choice["id"]), "superseded", setup_token=TOKEN)
    assert allocate(r, first) == choice
    assert allocate(r, second)["selected"] == "baseline" and not r.requests


def test_late_regression_fences_a_promoted_candidate_after_worker_validation(trial):
    r = trial
    digest = start(r, r.workflow)["binding_sha256"]
    reviewer, decision = complete_and_share(r, allocate(r, selected_keys(r, 1)[0]))
    judge(reviewer, r, decision, "acceptable")
    promote(r, digest)
    reviewer, later = complete_and_share(r, allocate(r, "later"))
    lease = ready(r, allocate(r, "waiting"))
    judge(reviewer, r, later, "regression")
    assert status(r)["state"] == "stale"
    with pytest.raises(StateMismatchError):
        r.jobs.mark_dispatched(r.actor, lease)
    assert r.jobs.inspect(r.actor, lease.job_id)["dispatched_at"] is None
    assert len(r.requests) == 2 and allocate(r, "after-defect")["selected"] == "baseline"


def test_dispatch_reopens_authority_and_the_verified_workflow_artifact(trial):
    r = trial
    start(r, r.workflow)
    lease = ready(r, allocate(r, selected_keys(r, 1)[0]))
    r.native.token[0] = "x" * 32
    with pytest.raises(StateMismatchError, match="receipt verification"):
        r.jobs.mark_dispatched(r.actor, lease)
    r.native.token[0] = TOKEN
    v = r.native
    artifact = v.service.result(v.actor, v.selection_id, UUID(r.done["id"]))["result"]["artifact"]
    root = load_workspace_sandbox(v.env.db, v.actor).path("artifacts")
    metadata = v.artifacts.metadata(v.actor, UUID(artifact["id"]))
    (root / metadata["locator"]).unlink()
    with pytest.raises(StateMismatchError, match="passing independent result verification"):
        r.jobs.mark_dispatched(r.actor, lease)
    assert r.jobs.inspect(r.actor, lease.job_id)["dispatched_at"] is None and not r.requests
