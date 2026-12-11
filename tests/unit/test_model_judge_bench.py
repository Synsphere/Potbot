import copy
import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from potbot.evaluation.model_judge_bench import (
    PROFILES,
    assess,
    build_catalog,
    equivalent,
    messages_for_case,
    summarise,
)

ROOT = Path(__file__).resolve().parents[2]


def catalog():
    return json.loads(
        (ROOT / "examples/model-judge-benchmark/catalog.json").read_text(encoding="utf-8")
    )


def authored_review(item):
    return json.dumps(
        dict(
            evaluation="Authored evaluator control; this is not model evidence.",
            criteria={
                key: dict(
                    met=met,
                    evidence=item["candidate_response"] if token is not None else "",
                    explanation="The retained criterion and trusted reference support this control verdict.",
                )
                for key, met in item["oracle"]["met"].items()
                for token in [item["oracle"]["evidence_tokens"][key]]
            },
            corrected_response=json.dumps(item["oracle"]["corrected_response"]),
            score=item["oracle"]["score"],
        )
    )


def test_balanced_calibration_and_actual_response_provenance():
    value = catalog()
    real = [
        item for item in value["cases"] if item["provenance"]["kind"] == "actual_model_response"
    ]
    assert build_catalog(real) == value
    assert len(value["cases"]) == 35 and len(real) == 15
    assert Counter(item["oracle"]["score"] for item in value["cases"]) == {
        0: 7,
        25: 7,
        50: 7,
        75: 7,
        100: 7,
    }
    assert len({item["provenance"]["author_weights_sha256"] for item in real}) == 6
    assert Counter(item["provenance"]["source_gold_position"] for item in real) == {
        0: 5,
        1: 5,
        2: 5,
    }


def test_oracles_and_candidate_author_identity_never_enter_either_prompt():
    for item in catalog()["cases"]:
        changed = copy.deepcopy(item)
        changed["oracle"] = {"hidden": "changed"}
        changed["provenance"] = {"author": "different"}
        for profile in PROFILES:
            assert messages_for_case(item, profile) == messages_for_case(changed, profile)
            packet = json.loads(messages_for_case(item, profile)[1]["content"])
            assert set(packet) == {"original_prompt", "candidate_response", "criteria"}


def test_both_authored_positive_controls_match_all_35_references():
    for item in catalog()["cases"]:
        short = assess(item, "score_only", json.dumps({"score": item["oracle"]["score"]}))
        detailed = assess(item, "written_evaluation", authored_review(item))
        assert short["valid"] and short["absolute_score_error"] == 0
        assert detailed["valid"] and detailed["criteria_correct"] == detailed["criteria_total"]
        assert detailed["corrected_response_validated"]
        assert detailed["grounded_quotes"] == detailed["quotes_total"]
        assert not detailed["textual_prose_verified"]


@pytest.mark.parametrize(
    "raw",
    [
        '{"score":true}',
        '{"score":101}',
        '{"score":"50"}',
        '{"score":50,"score":0}',
        '```json\n{"score":50}\n```',
    ],
)
def test_invalid_score_contracts_do_not_count_as_correct(raw):
    assert not assess(catalog()["cases"][0], "score_only", raw)["valid"]


def test_correct_prose_structure_does_not_validate_a_wrong_correction_or_quote():
    item = catalog()["cases"][0]
    review = json.loads(authored_review(item))
    review["corrected_response"] = '{"unrelated":"answer"}'
    key = next(iter(review["criteria"]))
    review["criteria"][key]["evidence"] = "invented quotation absent from the response"
    result = assess(item, "written_evaluation", json.dumps(review))
    assert result["valid"] and not result["corrected_response_validated"]
    assert result["grounded_quotes"] < result["quotes_total"]


def test_constant_midpoint_score_is_not_calibrated_correctness():
    value = catalog()
    rows = [
        dict(case_id=item["id"], profile="score_only", raw='{"score":50}', elapsed_ms=1)
        for item in value["cases"]
    ]
    result = summarise(value, rows)["profiles"]["score_only"]
    assert result["mean_absolute_score_error"] == 30 and result["exact_score_matches"] == 7
    assert result["rejects_correct"] == 7


def test_numeric_equality_never_treats_a_boolean_as_a_number():
    assert equivalent({"value": 4}, {"value": 4.0})
    assert not equivalent({"value": False}, {"value": 0})


def test_actual_candidate_bytes_match_their_retained_source_hashes():
    for item in catalog()["cases"]:
        if item["provenance"]["kind"] == "actual_model_response":
            assert (
                hashlib.sha256(item["candidate_response"].encode("utf-8")).hexdigest()
                == item["provenance"]["source_response_sha256"]
            )


def test_written_score_must_be_consistent_with_its_own_verdicts():
    item = next(item for item in catalog()["cases"] if item["oracle"]["score"] == 100)
    review = json.loads(authored_review(item))
    review["score"] = 0
    result = assess(item, "written_evaluation", json.dumps(review))
    assert result["valid"] and not result["score_consistent_with_verdicts"]
