from uuid import uuid4

import pytest

from potbot.api.automatic_routing import AutomaticRouting
from potbot.controller.atomic_tasks import AtomicOperation, TaskGraph
from potbot.controller.reasoning_route_choices import select_stage_routes, split_route_choices
from potbot.controller.reasoning_step_selection import step_scope
from potbot.controller.routed_reasoning import _plan
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import ModelRequirement
from potbot.persistence.schema import application_migrations


def plan():
    task = str(uuid4())
    return {
        "task": "Complete the task",
        "constraints": [],
        "evidence": [],
        "stages": [
            {
                "role": role,
                "policy_id": str(uuid4()),
                "request": {
                    "episode_id": task,
                    "job_type": "model.generate",
                    "input": {"max_output_tokens": 64},
                    "selected_models": [
                        {"provider": "ollama", "model": f"local-{i}", "role": specialization}
                    ],
                },
                "model_requirement": {"specialization": specialization, "difficulty": level},
            }
            for i, (role, specialization, level) in enumerate(
                [
                    ("hypothesis_generator", "planning", "easy"),
                    ("critic", "evaluation", "difficult"),
                    ("synthesizer", "coding", "medium"),
                ]
            )
        ],
    }


def test_each_stage_preserves_different_explicit_model_requirements():
    parsed, _, _ = _plan(plan())
    assert [stage["model_requirement"] for stage in parsed["stages"]] == [
        {"specialization": "planning", "difficulty": "simple"},
        {"specialization": "evaluation", "difficulty": "complex"},
        {"specialization": "coding", "difficulty": "standard"},
    ]
    assert step_scope(parsed, 1)["model_requirement"]["difficulty"] == "complex"
    altered = plan()
    altered["stages"][0]["model_requirement"]["difficulty"] = "medium"
    assert step_scope(_plan(altered)[0], 0) != step_scope(parsed, 0)


@pytest.mark.parametrize(
    "value", [{"specialization": "unknown"}, {"difficulty": "impossible"}, {"model": "override"}]
)
def test_invalid_requirements_do_not_become_model_authority(value):
    p = plan()
    p["stages"][0]["model_requirement"] = value
    with pytest.raises(InvalidInputError):
        _plan(p)


def test_same_stage_fallback_must_respect_explicit_specialization():
    p = plan()
    stage = p["stages"][0]
    backup = {
        **stage["request"],
        "selected_models": [{"provider": "gemini", "model": "large", "role": "planning"}],
    }
    stage["fallbacks"] = [{"policy_id": str(uuid4()), "request": backup}]
    normalized, choices, digest = split_route_choices(p)
    assert normalized["stages"][0]["model_requirement"]["difficulty"] == "easy"
    assert choices["hypothesis_generator"][0]["request"]["selected_models"][0]["role"] == "planning"
    assert len(digest) == 64
    backup["selected_models"][0]["role"] = "reasoning"
    with pytest.raises(InvalidInputError):
        split_route_choices(p)


def test_explicit_requirement_fails_closed_without_qualified_selector():
    with pytest.raises(StateMismatchError, match="enabled qualified"):
        select_stage_routes(None, WorkspaceContext(uuid4(), uuid4()), _plan(plan())[0], {})


def test_atomic_graph_freezes_individual_requirements_at_admission():
    graph = TaskGraph("Review and fix")
    graph.decompose(
        "root",
        (("review", "Compare two answers", ()), ("fix", "Propose code", ("review",))),
        model_requirements={
            "review": ModelRequirement("evaluation", "difficult"),
            "fix": ModelRequirement(None, "easy"),
        },
    )
    graph.admit_leaf(
        "review",
        operation=AtomicOperation("compare_two_answers", "evaluation", 1000, 1000),
        estimated_input_bytes=20,
    )
    graph.admit_leaf(
        "fix",
        operation=AtomicOperation("propose_code_patch", "coding", 1000, 1000),
        estimated_input_bytes=20,
    )
    assert graph.nodes["review"].model_requirement == ModelRequirement("evaluation", "complex")
    assert graph.nodes["fix"].model_requirement == ModelRequirement("coding", "simple")
    with pytest.raises(InvalidInputError):
        graph.set_model_requirement("review", ModelRequirement("reasoning", "easy"))


def test_requirements_do_not_override_deterministic_executor():
    graph = TaskGraph("Read and check")
    graph.decompose("root", (("read", "Read", ()), ("check", "Check", ())))
    graph.set_model_requirement("check", ModelRequirement("evaluation", "easy"))
    with pytest.raises(InvalidInputError):
        graph.admit_leaf(
            "check",
            operation=AtomicOperation("check_hash", "verification", 1024, 1000),
            estimated_input_bytes=20,
        )
    assert graph.nodes["check"].state == "needs_decomposition"


def test_atomic_selector_passes_explicit_role_and_difficulty_not_inferred():
    router = object.__new__(AutomaticRouting)
    context = WorkspaceContext(uuid4(), uuid4())
    router.context = context
    calls = []
    router.select = lambda *args: calls.append(args) or []
    router.select_atomic(
        context, "classify_failure", "short", ModelRequirement("evaluation", "difficult")
    )
    assert calls == [(context, "evaluation", "short", "complex")]
    with pytest.raises(InvalidInputError):
        router.select_atomic(context, "check_hash", "short", ModelRequirement("evaluation", "easy"))


def test_new_stage_guard_retains_existing_execution_fence():
    migration = next(m for m in application_migrations() if m.version == 72)
    assert migration.version == 72
    sql = migration.statements[0]
    assert "model_requirement" in sql and "specialization" in sql
    assert "routed_reasoning_effective_key" in sql
    assert "routed_reasoning_task_current(NEW)" in sql


def test_checked_plan_selects_three_independent_explicit_tiers(monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID

    from potbot.controller import reasoning_route_choices as routes
    from potbot.evaluation.routing_evidence import Candidate

    normalized, _, _ = _plan(plan())
    reviewer = uuid4()
    rows = []
    for stage in normalized["stages"]:
        selected = stage["request"]["selected_models"][0]
        rows.append(
            {
                "id": UUID(stage["policy_id"]),
                "epoch": 1,
                "reviewer_id": reviewer,
                "stage": "shadow",
                "review_id": uuid4(),
                "reserved_canary": False,
                "manifest": {
                    "role": selected["role"],
                    "atomic_kind": "verify_workflow_output",
                    "evaluation_plan_sha256": "a" * 64,
                    "baseline": {
                        "operation_id": "b" * 64,
                        "runtime_identity_sha256": "c" * 64,
                        "executor": {
                            "job_type": "model.generate",
                            "selected_models": [selected],
                            "input": {},
                        },
                    },
                },
                "recipe": {
                    "schema": "potbot-route-prompt-recipe/v1",
                    "model": selected["model"],
                    "role": stage["role"],
                    "variant": "model_role",
                    "output_contract": None if stage["role"] == "synthesizer" else "json_object_v1",
                },
            }
        )

    class Connection:
        def execute(self, sql, params):
            return SimpleNamespace(
                fetchall=lambda: [row for row in rows if row["id"] in params[-1]]
            )

    monkeypatch.setattr(
        routes,
        "recent_grades",
        lambda _db, _actor, _episode, _phase, _scope, ids: {p: [] for p in ids},
    )
    observed = []

    def qualify(actor, role, query, level):
        observed.append((role, level))
        selected = next(
            row["manifest"]["baseline"]["executor"]["selected_models"][0]
            for row in rows
            if row["manifest"]["role"] == role
        )
        return [Candidate(selected["provider"], selected["model"], "d" * 64, (role,))]

    decisions = select_stage_routes(
        Connection(), WorkspaceContext(uuid4(), uuid4()), normalized, {}, qualify=qualify
    )
    assert observed == [("planning", "simple"), ("evaluation", "complex"), ("coding", "standard")]
    assert all(len(item["qualification"]["ordered_policy_ids"]) == 1 for item in decisions.values())
    assert decisions["critic"]["qualification"]["difficulty"] == "complex"
