"""Owned, content-free explanations of the choices frozen at reasoning plan start."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from potbot.api import jobs_cli, routed_reasoning_cli
from potbot.api.ui_checked_reasoning import register_checked_reasoning_routes
from potbot.controller.reasoning_route_report import reasoning_routes
from potbot.controller.reasoning_step_selection import WORKFLOW_STEP, workflow_identity
from potbot.controller.routed_reasoning import ROLES
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import content_hash

ACTOR = WorkspaceContext(UUID(int=1), UUID(int=2))
RUN = UUID(int=3)
STEP = {
    "schema": WORKFLOW_STEP,
    "step_id": "venue-status",
    "workflow_revision": "a" * 64,
    "skill_revision": "b" * 64,
}


class Store:
    def __init__(self, row):
        self.row = row
        self.reads = 0

    @contextmanager
    def transaction(self, actor):
        assert actor == ACTOR
        yield self

    def execute(self, sql, args):
        self.reads += 1
        assert args == (ACTOR.workspace_id, ACTOR.principal_id, RUN)
        assert sql.startswith("SELECT r.route_choices, r.step_history,")
        assert "r.workspace_id=%s AND r.principal_id=%s AND r.id=%s" in sql
        assert "r.results" not in sql and "model_route_policies" not in sql
        return SimpleNamespace(fetchone=lambda: self.row)


def _profile(role, n, model):
    return {
        "step": role,
        "policy_id": str(UUID(int=n)),
        "model": model,
        "epoch": 3,
        "review_id": str(UUID(int=n + 100)),
        "review_current": True,
        "recipe_sha256": content_hash([role, model]),
        "runtime_sha256": content_hash(model),
        "evaluation_plan_sha256": "e" * 64,
        "attempts": 4,
        "tasks": 4,
        "adopted": 3,
        "completed_workflows": 2,
        "reviewed_acceptable": 2,
        "reviewed_regression": 0,
        "reviewed_inconclusive": 1,
        "fact_passes": 2,
        "fact_failures": 1,
        "last_graded_decision": "private field",
        "alternatives": [],
    }


def _row(index=2, status="held"):
    history = [
        _profile(role, 10 + n, model)
        for n, (role, model) in enumerate(
            zip(ROLES, ("Demo Small", "Demo Medium", "Demo Small"), strict=True)
        )
    ]
    main = history[index]
    role = ROLES[index]
    first = _profile(role, 50, "Demo Large")
    third = _profile(role, 22, "Demo Preview")
    if status != "available":
        third.update(review_current=False, review_id=None)
    main["alternatives"] = [third, first]
    candidates = []
    for source, state in ((first, "available"), (main, "available"), (third, status)):
        option = {k: source[k] for k in ("model", "policy_id", "epoch", "review_id")}
        candidates.append({**option, "status": state})
    tasks = {
        c["policy_id"]: {"passed": 2, "failed": 0} for c in candidates if c["status"] == "available"
    }
    tasks[first["policy_id"]] = {"passed": 0, "failed": 2}
    decision = {
        "candidates": candidates,
        "selected_policy_id": main["policy_id"],
        "learning": {
            "tasks": tasks,
            "sample_window": 32,
            "reason": "verified_alternative",
            "scope": {"role": role, "workflow": workflow_identity(STEP), "other": "private field"},
        },
    }
    return {
        "policies": [p["policy_id"] for p in history],
        "step_history": history,
        "route_choices": {
            "stages": {role: decision},
            "workflow_step": STEP,
            "request_sha256": "private field",
        },
    }


def _read(row):
    db = Store(row)
    report = reasoning_routes(db, ACTOR, RUN)
    assert db.reads == 1
    return report


@pytest.mark.parametrize("status", ["available", "held", "canary_only"])
def test_owned_stage_choices_preserve_declared_order_and_withhold_raw_data(status):
    report = _read(_row(status=status))
    assert report["schema"] == "potbot-reasoning-routes/v1" and report["basis"] == "plan_start"
    assert report["workflow_step"] == workflow_identity(STEP)
    assert "private field" not in json.dumps(report)
    draft, critic, final = report["stages"]
    assert draft["reason"] == critic["reason"] == "single_plan"
    assert draft["selected"]["comparable_tasks"] is None
    assert final["selected"]["comparable_tasks"] == {"passed": 2, "failed": 0}
    assert final["fallbacks"][0]["comparable_tasks"] == {"passed": 0, "failed": 2}
    assert final["reason"] == "verified_alternative"
    if status == "available":
        assert [p["model"] for p in final["fallbacks"]] == ["Demo Large", "Demo Preview"]
        assert not final["excluded"]
    else:
        assert len(final["fallbacks"]) == 1
        assert final["excluded"][0]["status"] == status
        assert final["excluded"][0]["comparable_tasks"] is None


def test_missing_history_or_legacy_reason_does_not_reconstruct_a_decision():
    row = _row()
    del row["route_choices"]["stages"][ROLES[2]]["learning"]
    assert _read(row)["stages"][2]["reason"] == "unrecorded"
    row.update(route_choices=None, step_history=None)
    result = _read(row)
    assert result["workflow_step"] is None
    assert all(s["reason"] == "no_snapshot" and s["selected"] is None for s in result["stages"])
    with pytest.raises(ScopeDeniedError):
        _read(None)


@pytest.mark.parametrize(
    ("reason", "metric"),
    [("lower_verified_cost", "money_microunits"), ("lower_reported_tokens", "provider_tokens")],
)
def test_comparisons_distinguish_token_counts_from_cost_and_require_savings(reason, metric):
    row = _row()
    learn = row["route_choices"]["stages"][ROLES[2]]["learning"]
    learn["reason"] = reason
    learn["tasks"][str(UUID(int=50))] = {"passed": 2, "failed": 0}
    comparison = {"first_total": 30, "selected_total": 18, "matched_inputs": 2, "metric": metric}
    learn["usage_comparison"] = comparison
    assert _read(row)["stages"][2]["usage_comparison"] == comparison
    for change in (
        {"matched_inputs": 1},
        {"matched_inputs": 3},
        {"selected_total": 30},
        {"metric": "estimate"},
    ):
        learn["usage_comparison"] = comparison | change
        with pytest.raises(StateMismatchError):
            _read(row)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_signed_study_requires_evaluation_and_early_step_scope(index):
    row = _row(index)
    role = ROLES[index]
    learn = row["route_choices"]["stages"][role]["learning"]
    proof = {"study_sha256": "e" * 64, "audit_sha256": "c" * 64}
    if index < 2:
        proof.update(role=role, step_scope_sha256=content_hash(learn["scope"]))
    learn.update(reason="signed_protected_study", protected_study=proof)
    stage = _read(row)["stages"][index]
    assert stage["audit_sha256"] == "c" * 64 and stage["study_sha256"] == "e" * 64
    if index < 2:
        learn["scope"]["other"] = "different"
        with pytest.raises(StateMismatchError):
            _read(row)
        learn["scope"]["other"] = "private field"
    proof["study_sha256"] = "1" * 64
    with pytest.raises(StateMismatchError):
        _read(row)


@pytest.mark.parametrize(
    "problem",
    [
        "order",
        "duplicate",
        "review",
        "epoch",
        "status",
        "scope",
        "history",
        "tasks",
        "trial",
        "runtime",
        "role",
        "reason",
        "workflow",
    ],
)
def test_damaged_evidence_fails_closed(problem):
    row = _row()
    stage = row["route_choices"]["stages"][ROLES[2]]
    learn = stage["learning"]
    chosen = row["step_history"][2]
    if problem == "order":
        row["policies"].reverse()
    elif problem == "duplicate":
        stage["candidates"][0] = stage["candidates"][1]
    elif problem == "review":
        stage["candidates"][1]["review_id"] = None
    elif problem == "epoch":
        stage["candidates"][0]["epoch"] = 4
    elif problem == "status":
        stage["candidates"][1]["status"] = "held"
    elif problem == "scope":
        learn["scope"]["workflow"] = None
    elif problem == "history":
        chosen["attempts"] = True
    elif problem == "tasks":
        learn["tasks"][chosen["policy_id"]]["passed"] = 31
    elif problem == "trial":
        learn.update(reason="comparison_trial", trial_key="d" * 64, trial_scope="c" * 64)
    elif problem == "runtime":
        chosen["runtime_sha256"] = "private field"
    elif problem == "role":
        chosen["step"] = ROLES[0]
    elif problem == "reason":
        learn["reason"] = "declared_order"
    elif problem == "workflow":
        row["route_choices"]["workflow_step"] = STEP | {"extra": "private field"}
    with pytest.raises(StateMismatchError, match="inconsistent") as exc:
        _read(row)
    assert "private field" not in str(exc.value)


def test_private_http_and_cli_read_the_same_report_without_advancing(monkeypatch, capsys):
    store = Store(_row())
    app = FastAPI()

    def authenticate(authorization):
        assert authorization == "Bearer demo"
        return ACTOR

    register_checked_reasoning_routes(
        app,
        store,
        authenticate,
        ("http://localhost",),
        ACTOR.workspace_id,
        lambda _: pytest.fail("setup"),
    )
    path = f"/v1/ui/checked-reasoning/{RUN}/routes"
    headers = {"Authorization": "Bearer demo"}
    with TestClient(app) as client:
        for invalid in (
            {},
            headers | {"Origin": "http://elsewhere"},
            headers | {"X-Potbot-Expected-Principal": str(RUN)},
        ):
            with pytest.raises(ScopeDeniedError):
                client.get(path, headers=invalid)
        with pytest.raises(InvalidInputError):
            client.get(path + "?prompt=hidden", headers=headers)
        assert store.reads == 0
        response = client.get(path, headers=headers)
        assert (
            response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
        )
        assert response.json() == _read(store.row)
    monkeypatch.setattr(jobs_cli, "database_context", lambda args: (store, ACTOR))
    argv = [
        "--workspace-id",
        str(ACTOR.workspace_id),
        "--principal-id",
        str(ACTOR.principal_id),
        "routes",
        str(RUN),
    ]
    assert routed_reasoning_cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out) == response.json()
    assert store.reads == 2
    store.row = None
    assert routed_reasoning_cli.main(argv) == 1
    assert "private field" not in capsys.readouterr().out


def test_specialist_qualification_report_keeps_only_qualified_fallbacks():
    row = _row(status="available")
    choice = row["route_choices"]["stages"]["synthesizer"]
    choice["learning"]["reason"] = "qualified_specialization"
    choice["qualification"] = {
        "specialization": "reasoning",
        "difficulty": "complex",
        "ordered_policy_ids": [choice["selected_policy_id"], choice["candidates"][2]["policy_id"]],
    }
    final = _read(row)["stages"][2]
    assert final["reason"] == "qualified_specialization"
    assert [p["model"] for p in final["fallbacks"]] == ["Demo Preview"]
    assert final["excluded"][0]["status"] == "not_qualified"
    assert final["qualification"]["specialization"] == "reasoning"
    assert final["legacy_specialization_mapping"] is True


def test_new_synthesis_route_requires_exact_explicit_specialization():
    row = _row(status="available")
    choice = row["route_choices"]["stages"]["synthesizer"]
    choice["learning"]["reason"] = "qualified_specialization"
    choice["model_requirement"] = {"specialization": "synthesis", "difficulty": "complex"}
    choice["qualification"] = {
        "specialization": "synthesis",
        "difficulty": "complex",
        "ordered_policy_ids": [choice["selected_policy_id"]],
    }
    result = _read(row)["stages"][2]
    assert result["qualification"]["specialization"] == "synthesis"
    assert "legacy_specialization_mapping" not in result
    # Historical reporting compatibility never permits reasoning evidence to
    # represent an explicitly synthesis-qualified stage.
    choice["qualification"]["specialization"] = "reasoning"
    with pytest.raises(StateMismatchError):
        _read(row)
    choice["qualification"]["specialization"] = "synthesis"
    choice["qualification"]["difficulty"] = "standard"
    with pytest.raises(StateMismatchError):
        _read(row)


def test_current_implicit_synthesis_report_does_not_mark_legacy():
    row = _row(status="available")
    choice = row["route_choices"]["stages"]["synthesizer"]
    choice["learning"]["reason"] = "qualified_specialization"
    choice["qualification"] = {
        "specialization": "synthesis",
        "difficulty": "complex",
        "ordered_policy_ids": [choice["selected_policy_id"]],
    }
    stage = _read(row)["stages"][2]
    assert stage["qualification"]["specialization"] == "synthesis"
    assert "legacy_specialization_mapping" not in stage
