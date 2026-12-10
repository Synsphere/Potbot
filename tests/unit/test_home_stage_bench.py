from __future__ import annotations

from copy import deepcopy

import pytest

from potbot.controller.model_route_bindings import prompt_recipe
from potbot.controller.reasoning_route_choices import protected_study_choice
from potbot.controller.reasoning_step_selection import WORKFLOW_STEP, step_scope
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.home_stage_bench import ROLES, benchmark_input, grade_stage, stage_cases
from potbot.models.prompt_compiler import EVIDENCE_FIRST_BRANCHES
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT


@pytest.mark.parametrize("role", ROLES)
def test_evidence_first_compiles_the_same_packet_and_contract(role):
    case = stage_cases(seed=7, count=1, prepared=True)[0]
    default = benchmark_input("qwen3.5:0.8b", role, case, ollama_layout=True)
    revised = benchmark_input("qwen3.5:0.8b", role, case, ollama_layout=True, evidence_first=True)
    assert revised[1:3] == default[1:3]
    assert len(revised[0]) < len(default[0])
    assert revised[3] != default[3]
    assert "lowest_cost_ids" in revised[1]
    assert '"reference"' not in revised[1]


def test_hypothesis_requires_labelled_values_and_correct_reference():
    case = stage_cases(seed=7, count=1)[0]
    ref = case["reference"]
    capacity, cost = ref["values"]
    proposal = {
        "hypothesis": f"{ref['record']}: capacity {capacity}, cost {cost}",
        "assumptions": [],
        "questions": [],
    }

    def grade(text):
        answer = {"hypotheses": [proposal | {"hypothesis": text}]}
        return grade_stage("hypothesis_generator", case, canonical_json(answer))

    assert grade(proposal["hypothesis"]) == {"contract_passed": True, "grounded_passed": True}
    assert grade(f"{ref['record']} has a capacity of {capacity} and a cost of {cost}.")[
        "grounded_passed"
    ]
    for output in (
        ref["record"],
        f"{ref['record']}: capacity {cost}, cost {capacity}",
        f"{ref['record']}: capacity {capacity}, cost {cost}.5",
        f"{ref['record']}: capacity of at least {capacity}, cost {cost}",
    ):
        assert grade(output) == {"contract_passed": True, "grounded_passed": False}


def test_critique_checks_coverage_and_keeps_only_supported_branches():
    cases = stage_cases(seed=7, count=8, prepared=True)
    controls = {
        (
            case["facts"]["evidence"][0]["facts"]["kind"],
            len(case["contexts"]["critic"]["branches"]),
            tuple(case["reference"]["keep"]),
        )
        for case in cases
    }
    assert len(controls) == 8
    for case in cases:
        expected = case["reference"]["keep"]
        rows = []
        for branch in case["contexts"]["critic"]["branches"]:
            node_id = branch["node_id"]
            rows.append(
                {
                    "node_id": node_id,
                    "relevance": 4,
                    "evidence_alignment": 4 if node_id in expected else 0,
                    "falsification_risk": 0,
                    "uncertainty": 0,
                    "recommendation": "keep" if node_id in expected else "reject",
                    "rationale": "Compare the record with the specified check.",
                    "issues": [],
                    "tests": [],
                }
            )
        grade = grade_stage("critic", case, canonical_json({"evaluations": rows}))
        assert grade == {"contract_passed": True, "grounded_passed": True}
        rows[0]["recommendation"] = "reject" if rows[0]["recommendation"] == "keep" else "keep"
        wrong = grade_stage("critic", case, canonical_json({"evaluations": rows}))
        assert wrong == {"contract_passed": True, "grounded_passed": False}
        assert not grade_stage("critic", case, '{"evaluations":[]}')["contract_passed"]


@pytest.mark.parametrize("role", ROLES)
def test_protected_early_study_requires_exact_workflow_and_both_reviews(role):
    stage = {
        "role": role,
        "policy_id": "baseline",
        "request": {
            "job_type": "model.generate",
            "input": {"seed": 0, "temperature": 0, "max_output_tokens": 384},
            "selected_models": [{"provider": "ollama", "model": "baseline"}],
        },
    }
    plan = {
        "task": "Check one archive record",
        "evidence": [],
        "constraints": ["Use the archived observations"],
        "workflow_step": {
            "schema": WORKFLOW_STEP,
            "step_id": "check-archive-record",
            "workflow_revision": "a" * 64,
            "skill_revision": None,
        },
        "answer_check": {"kind": "minimum_cost"},
        "stages": [stage],
    }
    scope = step_scope(plan, 0)
    study = {
        "study_sha256": "b" * 64,
        "audit_sha256": "c" * 64,
        "baseline_manifest_sha256": "d" * 64,
        "max_output_tokens": 384,
        "step_scope_sha256": content_hash(scope),
    }
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": "smaller",
        "role": role,
        "variant": ROLE_SCHEMA_VARIANT,
        "output_contract": "json_object_v1",
        "context_profile": EVIDENCE_FIRST_BRANCHES,
        "protected_study": study,
    }
    assert prompt_recipe(recipe) == recipe
    with pytest.raises(InvalidInputError):
        prompt_recipe(
            recipe
            | {
                "protected_study": {
                    key: value for key, value in study.items() if key != "step_scope_sha256"
                }
            }
        )
    same = {
        "review_evidence_sha256": study["audit_sha256"],
        "manifest": {
            "atomic_kind": "verify_workflow_output",
            "evaluation_plan_sha256": study["study_sha256"],
        },
    }
    policies = {
        "baseline": {
            **same,
            "manifest_sha256": study["baseline_manifest_sha256"],
            "recipe": {"variant": ROLE_SCHEMA_VARIANT},
        },
        "candidate": {**same, "recipe": recipe, "manifest_sha256": "e" * 64},
    }
    eligible = ["baseline", "candidate"]
    picked, proof = protected_study_choice(plan, stage, policies, eligible, scope=scope)
    assert picked == "candidate" and proof["role"] == role
    assert proof["step_scope_sha256"] == study["step_scope_sha256"]
    for course in (scope | {"workflow": None}, scope | {"constraints_sha256": "f" * 64}):
        assert protected_study_choice(plan, stage, policies, eligible, scope=course) is None
    for policy_id in eligible:
        changed = deepcopy(policies)
        changed[policy_id]["review_evidence_sha256"] = None
        assert protected_study_choice(plan, stage, changed, eligible, scope=scope) is None
