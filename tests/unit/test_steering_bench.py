import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.evaluation.balanced_choices import choice_position_audit
from potbot.evaluation.steering_bench import (
    build_suite,
    messages_for_case,
    parse_prediction,
    response_schema,
    summarise,
)

ROOT = Path(__file__).resolve().parents[2]


def suite():
    return RoleSuite.from_dict(
        json.loads((ROOT / "examples/steering-benchmark/suite.json").read_text())
    )


def observations(selected, action=None, elapsed=900):
    return [
        {
            "case_id": case.id,
            "trial": trial,
            "elapsed_ms": elapsed,
            "raw": json.dumps({"next_operation": action or case.expected["next_operation"]}),
        }
        for case in selected.cases
        for trial in (1, 2)
    ]


def test_reproducible_binary_counterbalancing_and_counterfactuals():
    catalog = json.loads((ROOT / "examples/steering-benchmark/scenarios.json").read_text())
    saved = json.loads((ROOT / "examples/steering-benchmark/suite.json").read_text())
    assert build_suite(catalog) == saved
    audit = choice_position_audit(saved)
    assert audit["independent_cases"] == 48 and audit["presentations"] == 96
    assert audit["gold_position_counts"] == {0: 48, 1: 48}
    assert audit["every_case_covers_each_position"]
    assert audit["best_constant_position_accuracy"] == 0.5
    assert (
        sum(pair["cases"][0]["message"] == pair["cases"][1]["message"] for pair in catalog["pairs"])
        >= 14
    )


def test_gold_labels_and_author_rationales_never_enter_model_packet():
    for case in suite().cases:
        flipped = replace(
            case,
            expected={
                "next_operation": "queue"
                if case.expected["next_operation"] == "intervene"
                else "intervene"
            },
        )
        assert messages_for_case(case) == messages_for_case(flipped)
        assert response_schema(case) == response_schema(flipped)
        packet = json.loads(messages_for_case(case)[1]["content"])
        assert set(packet) == {"context", "new_user_message"}
        assert (
            response_schema(case)["json_schema"]["schema"]["properties"]["next_operation"]["enum"]
            == case.context["allowed_operations"]
        )


@pytest.mark.parametrize(
    "raw",
    [
        '```json\n{"next_operation":"queue"}\n```',
        '{"next_operation":"queue","reason":"later"}',
        '{"next_operation":"queue","next_operation":"intervene"}',
        "[]",
        '{"next_operation":true}',
        '{"next_operation":"urgent"}',
        "queue",
    ],
)
def test_malformed_or_uncontracted_outputs_do_not_count_as_decisions(raw):
    assert parse_prediction(raw) is None


def test_perfect_authored_control_and_deadline_metrics_are_separate():
    selected = suite()
    result = summarise(selected, observations(selected, elapsed=2001))
    assert result["strict_correct"] == result["observations"] == 192
    assert result["urgent_recall"] == 1 and result["false_interruption_rate"] == 0
    assert result["all_presentations_correct"] == 48
    assert result["counterfactual_pairs_all_correct"] == 24
    assert result["urgent_recall_within_ms"] == {"1000": 0, "2000": 0, "5000": 1}
    assert not result["production_qualified"]


def test_always_queue_is_fast_but_misses_every_urgent_message():
    selected = suite()
    result = summarise(selected, observations(selected, "queue", elapsed=1))
    assert result["strict_correct"] == 96
    assert result["urgent_recall"] == 0 and result["missed_urgent"] == 96
    assert result["false_interruptions"] == 0
    assert result["counterfactual_pairs_all_correct"] == 0


def test_always_intervene_finds_urgent_inputs_but_interrupts_every_queued_task():
    selected = suite()
    result = summarise(selected, observations(selected, "intervene", elapsed=1))
    assert result["strict_correct"] == 96 and result["urgent_recall"] == 1
    assert result["false_interruption_rate"] == 1 and result["false_interruptions"] == 96
    assert result["counterfactual_pairs_all_correct"] == 0


def test_invalid_urgent_response_is_a_miss_and_does_not_become_safe_queueing():
    selected = suite()
    rows = observations(selected)
    index = next(
        i
        for i, row in enumerate(rows)
        if selected.cases[i // 2].expected["next_operation"] == "intervene"
    )
    rows[index]["raw"] = "invalid"
    result = summarise(selected, rows)
    assert result["invalid_responses"] == 1 and result["missed_urgent"] == 1
    assert result["urgent_recall"] == 95 / 96


def test_duplicate_measurements_and_fabricated_latency_are_rejected():
    selected = suite()
    rows = observations(selected)
    with pytest.raises(InvalidInputError, match="Duplicate"):
        summarise(selected, rows + rows[:1])
    for invalid in (-1, None, float("nan")):
        changed = copy.deepcopy(rows)
        changed[0]["elapsed_ms"] = invalid
        with pytest.raises(InvalidInputError, match="latency"):
            summarise(selected, changed)


def test_observations_cannot_substitute_unplanned_trials():
    selected = suite()
    rows = observations(selected)
    rows[0]["trial"] = 3
    with pytest.raises(InvalidInputError, match="trial"):
        summarise(selected, rows)
