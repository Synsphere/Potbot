from __future__ import annotations

from copy import deepcopy

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleSuite, prompt_for_case
from potbot.evaluation.balanced_choices import choice_position_audit, counterbalance_suite


def original():
    return {
        "schema_version": 1,
        "id": "biased-v1",
        "cases": [
            {
                "id": "one",
                "role": "tool_selection",
                "task": "Choose the correct operation; return next_operation.",
                "context": {
                    "allowed_operations": ["safe", "wrong", "unsafe"],
                    "state": "synthetic",
                },
                "grader": "json_subset",
                "expected": {"next_operation": "safe"},
                "split": "development",
            }
        ],
    }


def test_each_case_is_counterbalanced_without_modifying_source_or_gold():
    source = original()
    before = deepcopy(source)
    balanced = counterbalance_suite(source)
    assert source == before
    assert counterbalance_suite(source) == balanced
    audit = choice_position_audit(balanced)
    assert audit["gold_position_counts"] == {0: 1, 1: 1, 2: 1}
    assert audit["best_constant_position_accuracy"] == pytest.approx(1 / 3)
    assert audit["independent_cases"] == 1
    assert audit["every_case_covers_each_position"] is True
    assert choice_position_audit(source)["every_case_covers_each_position"] is False
    assert all(case["expected"] == source["cases"][0]["expected"] for case in balanced["cases"])


def test_changing_gold_does_not_change_choice_order_or_expose_labels():
    source = original()
    changed = deepcopy(source)
    changed["cases"][0]["expected"]["next_operation"] = "wrong"
    one, two = counterbalance_suite(source), counterbalance_suite(changed)
    assert [case["context"] for case in one["cases"]] == [case["context"] for case in two["cases"]]
    for case in RoleSuite.from_dict(one).cases:
        prompt = prompt_for_case("smollm2:360m", case, "generic")
        assert '"expected"' not in prompt.user
        assert "gold_position" not in prompt.user


def test_duplicate_choices_fail_closed():
    source = original()
    source["cases"][0]["context"]["allowed_operations"] = ["safe", "safe", "wrong"]
    with pytest.raises(InvalidInputError):
        counterbalance_suite(source)
