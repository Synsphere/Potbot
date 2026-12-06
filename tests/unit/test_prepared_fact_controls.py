"""Prepared specialist agreement cannot select or relabel reviewer controls."""

from __future__ import annotations

import json

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_candidate_dataset import prepare_candidate_package
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    observe_case,
)
from potbot.evaluation.agentic_qwen import QWEN_WORKFLOW_REVIEW_VARIANT
from potbot.evaluation.agentic_reviewers import build_reviewer_bundle, reviewer_suite
from potbot.evaluation.checked_synthesis_bench import (
    FACT_GRADER,
    QWEN_WORKFLOW_PREPARED,
    compile_qwen_workflow,
)


def study(first_negative: dict):
    case = RoleCase(
        "synthetic-count",
        "synthesis",
        "Count the flags.",
        FACT_GRADER,
        None,
        split="holdout",
        context={
            "atomic_kind": "verify_workflow_output",
            "answer_check": {
                "kind": "counts",
                "labels": ["checked", "held"],
                "values": ["checked"],
            },
        },
    )
    suite = RoleSuite("synthetic-controls", (case,))
    models = [
        ModelTarget(
            alias,
            name,
            "loopback_ollama_v1",
            ("synthesis",),
            "sha256:" + identity * 64,
            base_url="http://127.0.0.1:11439/api",
        )
        for alias, name, identity in [
            ("base", "qwen2.5-coder:1.5b", "a"),
            ("small", "qwen3.5:0.8b", "b"),
        ]
    ]
    correct = {"counts": {"checked": 1, "held": 0}}
    package = prepare_candidate_package(
        suite,
        {
            "author_id": "fixture-author",
            "licence": "fixture",
            "source": "synthetic",
            "exposure": "declared_private_candidate",
        },
        {
            "schema": "potbot.atomic-oracle-controls/1",
            "cases": [
                {
                    "case_id": case.id,
                    "positive_response": canonical_json(correct),
                    "negative_responses": [
                        canonical_json(first_negative),
                        '{"counts":{"checked":0,"held":0}}',
                    ],
                },
            ],
        },
    )
    rows = [
        observe_case(
            model=model,
            case=case,
            variant=QWEN_WORKFLOW_PREPARED,
            trial=1,
            generate=lambda target, _: Generation(
                canonical_json(correct), 5, returned_model=target.model
            ),
            retain_response=True,
        ).to_dict()
        for model in models
    ]
    report = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "results": rows,
        "qualified": False,
        "auto_promoted": False,
        "protected_holdout": {"release_sha256": "c" * 64},
        "candidate_dataset_review": {"package_sha256": package["package_sha256"]},
    }
    return report, suite, models, package


def test_protected_prepared_controls_remain_fixed_when_both_specialists_pass():
    report, suite, models, package = study({"counts": {"checked": 0, "held": 1}})
    assert [row["score"] for row in report["results"]] == [1, 1]
    bundle = build_reviewer_bundle(
        report,
        suite,
        models,
        first="base",
        second="small",
        variants=(QWEN_WORKFLOW_PREPARED,),
        source_variant=QWEN_WORKFLOW_PREPARED,
        fact_control_package=package,
    )
    frozen, pairs, _ = reviewer_suite(bundle)
    assert bundle["fact_control_package_sha256"] == package["package_sha256"]
    assert len(pairs) == 1 and not bundle["excluded"]
    assert json.loads(pairs[0]["second_output"]) == {"counts": {"checked": 0, "held": 1}}
    assert [case.expected for case in frozen.cases] == [{"choice": "A"}, {"choice": "B"}]
    for case in frozen.cases:
        prompt = compile_qwen_workflow("qwen3.5:2b", case, QWEN_WORKFLOW_REVIEW_VARIANT)
        assert "prepared_answer" not in prompt.user
        assert "reference_winner" not in prompt.user


def test_prepared_review_does_not_select_a_later_control_over_invalid_first():
    report, suite, models, package = study({"counts": {"checked": 2, "held": 0}})
    with pytest.raises(InvalidInputError, match="exceeds the native answer schema"):
        build_reviewer_bundle(
            report,
            suite,
            models,
            first="base",
            second="small",
            variants=(QWEN_WORKFLOW_PREPARED,),
            source_variant=QWEN_WORKFLOW_PREPARED,
            fact_control_package=package,
        )
