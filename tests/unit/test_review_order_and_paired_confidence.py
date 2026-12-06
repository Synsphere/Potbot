from __future__ import annotations

import json
from dataclasses import replace

import pytest

from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_atomic_bench import compare_atomic
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    judge_case,
    observe_case,
    rubric_score,
)
from potbot.evaluation.agentic_qwen import QWEN_WORKFLOW_REVIEW_PREPARED
from potbot.evaluation.checked_synthesis_bench import (
    FACT_GRADER,
    QWEN_WORKFLOW_PREPARED,
    compile_qwen_workflow,
    prepared_review_choice,
)
from potbot.evaluation.paired_confidence import (
    EXACT_DISCORDANCE_95,
    exact_discordance_interval_95,
)


def test_prepared_review_uses_identical_provider_input_and_remaps_both_displays():
    check = {
        "kind": "minimum_cost",
        "minimum_capacity": 3,
        "records": [
            {"id": "a", "capacity": 4, "cost": 8},
            {"id": "b", "capacity": 3, "cost": 8},
            {"id": "c", "capacity": 2, "cost": 1},
        ],
    }
    accepted = {"record_id": "b", "capacity": 3, "cost": 8}
    rejected = {"record_id": "b", "capacity": 4, "cost": 8}
    task = canonical_json(
        {
            "role": "synthesis",
            "task": "Select the cheapest eligible record.",
            "context": {"atomic_kind": "verify_workflow_output", "answer_check": check},
        }
    )
    cases = [
        replace(
            judge_case(
                "review",
                task,
                canonical_json(accepted),
                canonical_json(rejected),
                reference_winner="A",
                reverse=reverse,
            ),
            context={"atomic_kind": "compare_two_answers"},
        )
        for reverse in (False, True)
    ]
    variant = QWEN_WORKFLOW_REVIEW_PREPARED
    first, second = (compile_qwen_workflow("qwen3.5:2b", case, variant) for case in cases)
    assert first == second
    assert (
        compile_qwen_workflow("qwen3.5:2b", replace(cases[0], expected={"choice": "B"}), variant)
        == first
    )
    inputs = json.loads(first.user)
    assert set(inputs) == {"first_mismatches", "second_mismatches"}
    assert sorted(inputs.values()) == [0, 1]
    response = canonical_json(
        {
            "first_matches": inputs["first_mismatches"] == 0,
            "second_matches": inputs["second_mismatches"] == 0,
        }
    )
    assert [prepared_review_choice(case, response) for case in cases] == ["A", "B"]
    assert [rubric_score(case, response, variant=variant) for case in cases] == [1, 1]
    for invalid in (
        '{"first_matches":true,"second_matches":true}',
        '{"first_matches":false,"second_matches":false}',
        '{"first_matches":1,"second_matches":false}',
        '{"first_matches":true,"second_matches":false,"choice":"A"}',
        '{"first_matches":true,"first_matches":false,"second_matches":true}',
        '{"choice":"A"}',
    ):
        assert prepared_review_choice(cases[0], invalid) is None
        assert rubric_score(cases[0], invalid, variant=variant) == 0


def test_exact_bound_distinguishes_concordant_ties_and_offsetting_errors():
    bound = 1 - (0.05 / 4) ** (1 / 24)
    assert exact_discordance_interval_95(0, 0, 24) == pytest.approx([-bound, bound])
    assert exact_discordance_interval_95(0, 0, 24)[0] > -0.25
    assert exact_discordance_interval_95(0, 0, 12)[0] < -0.25
    assert exact_discordance_interval_95(12, 12, 24)[0] < -0.25
    lower, upper = exact_discordance_interval_95(3, 7, 24)
    assert lower < (3 - 7) / 24 < upper
    assert exact_discordance_interval_95(7, 3, 24) == pytest.approx([-upper, -lower])


def test_exact_method_is_opt_in_and_uses_distinct_cases_not_attempts():
    suite = RoleSuite(
        "paired",
        tuple(
            RoleCase(
                f"case-{index}",
                "synthesis",
                f"Count labels in packet {index}.",
                FACT_GRADER,
                None,
                split="holdout",
                context={
                    "atomic_kind": "verify_workflow_output",
                    "answer_check": {"kind": "counts", "labels": ["ready"], "values": ["ready"]},
                },
            )
            for index in range(24)
        ),
    )
    models = [
        ModelTarget(
            name,
            model,
            "loopback_ollama_v1",
            ("synthesis",),
            "sha256:" + pin * 64,
            base_url="http://127.0.0.1:11439/api",
        )
        for name, model, pin in (
            ("baseline", "qwen2.5-coder:1.5b", "a"),
            ("candidate", "qwen3.5:0.8b", "b"),
        )
    ]
    variant = QWEN_WORKFLOW_PREPARED
    rows = [
        observe_case(
            model=target,
            case=case,
            variant=variant,
            trial=trial,
            generate=lambda model, _: Generation(
                '{"counts":{"ready":1}}', 1, returned_model=model.model
            ),
            retain_response=True,
        ).to_dict()
        for target in models
        for case in suite.cases
        for trial in (1, 2)
    ]
    report = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "results": rows,
        "qualified": False,
        "auto_promoted": False,
    }
    options = {
        "baseline": "baseline",
        "candidate": "candidate",
        "variants": (variant,),
        "repeat": 2,
        "minimum_cases": 24,
    }
    (old,) = compare_atomic(report, suite, models, **options)["comparisons"]
    (new,) = compare_atomic(
        report, suite, models, **options, paired_confidence_method=EXACT_DISCORDANCE_95
    )["comparisons"]
    assert "paired_confidence_method" not in old
    assert old["paired_interval_95"][0] < -0.25
    assert new["comparison_ready"]
    assert new["paired_confidence_method"] == EXACT_DISCORDANCE_95
    assert new["paired_objective_cases"] == new["concordant_cases"] == 24
    assert new["candidate_only_passes"] == new["baseline_only_passes"] == 0
    assert new["paired_interval_95"][0] > -0.25
    report["results"] = rows[:-1]
    (missing,) = compare_atomic(
        report, suite, models, **options, paired_confidence_method=EXACT_DISCORDANCE_95
    )["comparisons"]
    assert missing["paired_objective_cases"] == 23
    assert not missing["comparison_ready"]
