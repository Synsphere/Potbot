"""No model server or external tool needed for this new judge profile."""

import json

import pytest

from potbot.evaluation.hard_judging_bench import judge, main, oracle, packet, run_suite
from potbot.evaluation.hard_judging_cases import PAIRS
from potbot.evaluation.workflow_reliability_bench import encode


def by_id(case_id):
    return next(case for case in PAIRS if case.id == case_id)


def from_packet(case, data):
    return ("X", "Y") if data["candidate_answers"]["A"] == case.x else ("Y", "X")


def test_reference_is_selfcheck_only_and_uses_both_orders():
    outcome = run_suite(PAIRS, None)
    assert outcome["mode"] == "authored_reference_self_check"
    assert outcome["model_qualified"] is False
    assert outcome["case_count"] == 16
    assert outcome["presentation_count"] == 32
    assert outcome["correct"] == 32
    assert outcome["both_correct_pairs"] == 16
    assert outcome["comparable_pairs"] == 16
    assert outcome["preference_invariant_pairs"] == 16
    assert outcome["criterion_invariant_pairs"] == 16
    assert outcome["wrong"] == outcome["malformed"] == 0


@pytest.mark.parametrize("case_id", ["HJ02", "HJ04", "HJ05", "HJ16"])
def test_real_and_compensated_ties_survive_reversal(case_id):
    case = by_id(case_id)
    a = oracle(case, ("X", "Y"))
    b = oracle(case, ("Y", "X"))
    assert a["winner"] == b["winner"] == "tie"
    assert a["met"]["A"] == b["met"]["B"]
    assert a["met"]["B"] == b["met"]["A"]
    if case_id in {"HJ02", "HJ05"}:
        assert a["met"]["A"] != a["met"]["B"]


def test_reversed_wrong_consistent_preferences_not_mistaken_for_accuracy():
    case = by_id("HJ08")

    def prefer_polish(_system, cases):
        order = from_packet(case, cases[0])
        reply = oracle(case, order)
        reply["met"]["A"], reply["met"]["B"] = reply["met"]["B"], reply["met"]["A"]
        reply["winner"] = "A" if reply["winner"] == "B" else "B"
        return encode(reply)

    result = run_suite([case], prefer_polish)
    assert result["wrong"] == 2
    assert result["malformed"] == 0
    assert result["both_correct_pairs"] == 0
    assert result["preference_invariant_pairs"] == 1
    assert result["criterion_invariant_pairs"] == 1
    assert result["declared_consistent_with_weights"] == 2


def test_always_pick_a_fails_order_invariance_and_weight_consistency():
    case = by_id("HJ10")

    def first(_system, cases):
        reply = oracle(case, from_packet(case, cases[0]))
        return encode({**reply, "winner": "A"})

    result = run_suite([case], first)
    assert result["correct"] == result["wrong"] == 1
    assert result["winner_correct"] == 1
    assert result["criteria_exact"] == 2
    assert result["declared_consistent_with_weights"] == 1
    assert result["preference_invariant_pairs"] == 0
    assert result["criterion_invariant_pairs"] == 1


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "{",
        '{"winner":"A","winner":"B","met":{}}',
        '{"winner":"a","met":{}}',
        '{"winner":"tie","met":{}}',
    ],
)
def test_malformed_output_never_looks_like_a_wrong_but_comparable_pair(raw):
    case = by_id("HJ03")
    result = run_suite([case], lambda _s, _p: raw)
    assert result["malformed"] == 2
    assert result["wrong"] == 0
    assert result["comparable_pairs"] == 0
    assert result["pairs"][0]["preference_invariant"] is None


def test_strict_json_schema_requires_bool_not_integer():
    case = by_id("HJ01")
    order = ("X", "Y")
    reply = oracle(case, order)
    reply["met"]["A"]["i"] = 1
    assert judge(case, order, encode(reply))["outcome"] == "malformed"


def test_packet_contains_no_case_id_other_order_or_gold():
    case = by_id("HJ04")
    order = ("Y", "X")
    public = packet(case, order)
    assert set(public) == {"source_packet", "criteria", "candidate_answers"}
    assert set(public["candidate_answers"]) == {"A", "B"}
    assert public["candidate_answers"]["A"] == case.y
    assert case.id not in encode(public)
    assert "gold" not in encode(public).casefold()


def test_cli_runs_both_orders_and_refuses_existing_receipt(tmp_path):
    output = tmp_path / "reference.json"
    options = ["--reference", "--case", "HJ12", "--output", str(output)]
    assert main(options) == 0
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["correct"] == 2
    assert saved["model_qualified"] is False
    assert len(saved["catalog_sha256"]) == 64
    assert saved["protocol"] == "weighted_boolean_matrix_json_v1"
    with pytest.raises(SystemExit) as error:
        main(options)
    assert error.value.code == 2
