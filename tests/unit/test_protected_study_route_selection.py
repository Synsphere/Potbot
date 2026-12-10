from __future__ import annotations

from copy import deepcopy

import pytest

from potbot.controller.model_route_bindings import prompt_recipe
from potbot.controller.reasoning_route_choices import protected_study_choice
from potbot.domain.errors import InvalidInputError
from potbot.models.prompt_compiler import CHECKED_FACTS_ONLY, CHECKED_FACTS_PREPARED

STUDY = {
    "study_sha256": "a" * 64,
    "audit_sha256": "b" * 64,
    "baseline_manifest_sha256": "c" * 64,
    "max_output_tokens": 128,
}


def test_study_binding_is_only_valid_on_a_prepared_recipe():
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": "qwen3.5:0.8b",
        "role": "synthesizer",
        "variant": "model_role_schema_v1",
        "output_contract": "json_object_v1",
        "context_profile": CHECKED_FACTS_PREPARED,
        "protected_study": STUDY,
    }
    assert prompt_recipe(recipe) == recipe
    with pytest.raises(InvalidInputError):
        prompt_recipe(recipe | {"context_profile": CHECKED_FACTS_ONLY})
    with pytest.raises(InvalidInputError):
        prompt_recipe(recipe | {"protected_study": STUDY | {"audit_sha256": "unverified"}})


def test_study_choice_requires_both_current_reviews_and_matching_prepared_inputs():
    plan = {"answer_check": {"kind": "counts"}}
    stage = {
        "role": "synthesizer",
        "policy_id": "baseline",
        "request": {
            "job_type": "model.generate",
            "input": {"max_output_tokens": 128, "seed": 0, "temperature": 0},
            "selected_models": [{"provider": "ollama", "model": "qwen2.5-coder:1.5b"}],
        },
    }
    common = {
        "review_evidence_sha256": STUDY["audit_sha256"],
        "manifest": {
            "atomic_kind": "verify_workflow_output",
            "evaluation_plan_sha256": STUDY["study_sha256"],
        },
    }
    policies = {
        "baseline": {
            **common,
            "manifest_sha256": STUDY["baseline_manifest_sha256"],
            "recipe": {"context_profile": CHECKED_FACTS_PREPARED},
        },
        "candidate": {
            **common,
            "manifest_sha256": "d" * 64,
            "recipe": {"context_profile": CHECKED_FACTS_PREPARED, "protected_study": STUDY},
        },
    }
    eligible = ["baseline", "candidate"]
    assert protected_study_choice(plan, stage, policies, eligible) == (
        "candidate",
        {"study_sha256": STUDY["study_sha256"], "audit_sha256": STUDY["audit_sha256"]},
    )
    assert protected_study_choice({}, stage, policies, eligible) is None
    assert protected_study_choice(plan, stage, policies, ["baseline"]) is None
    assert protected_study_choice(plan, stage, policies, ["candidate"]) is None
    for policy in eligible:
        changed = deepcopy(policies)
        changed[policy]["review_evidence_sha256"] = None
        assert protected_study_choice(plan, stage, changed, eligible) is None
    changed = deepcopy(policies)
    changed["baseline"]["manifest_sha256"] = "e" * 64
    assert protected_study_choice(plan, stage, changed, eligible) is None
    changed_stage = deepcopy(stage)
    changed_stage["request"]["input"]["max_output_tokens"] = 384
    assert protected_study_choice(plan, changed_stage, policies, eligible) is None
