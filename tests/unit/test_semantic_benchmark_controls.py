import json
from collections import Counter
from dataclasses import asdict

import pytest

from potbot.evaluation.paraphrase_probes import TIERS, cases
from potbot.evaluation.paraphrase_review import prepare, score
from potbot.evaluation.semantic_probes import RELATIONS, diversity_cases, entailment_cases


@pytest.mark.parametrize("tier", TIERS)
def test_entailment_balanced_and_disjoint(tier):
    a, b = entailment_cases(tier, "screen"), entailment_cases(tier, "extended")
    assert not {c.source for c in a} & {c.source for c in b}
    for group in (a, b):
        assert Counter(c.relation for c in group) == {r: 3 for r in RELATIONS}
        for case in group:
            assert case.outcome(json.dumps({"relation": case.relation})) == "correct"
            assert case.outcome('{"relation":"uncertain"}') == "needs_review"
            assert case.outcome('{"relation":"garbage"}') == "invalid_format"
            assert (
                case.outcome(
                    json.dumps({"relation": next(r for r in RELATIONS if r != case.relation)})
                )
                == "meaning_changed"
            )


def bank_fixture():
    ids = {
        "compact23": "b1ad50b6012e86e34be2640263f71c61072343097f49f2694a95c284a7f5b117",
        "control24": "d8aea10c8e67c51ca2d93856163b9d1270f8feb7618b03d13b8765cd726d8881",
    }
    return {
        "schema": "BFL-paraphrase-bank/1",
        "sourceRun": 51981473040,
        "sourceGenomes": ids,
        "groups": [
            {
                "groupId": f"{i:024x}",
                "split": "screen" if i < 8 else "holdout",
                "stories": [
                    {"codec": k, "story": f"story {k} {i}", "clause": f"clause {k} {i}"}
                    for k in ids
                ],
            }
            for i in range(32)
        ],
    }


def test_diversity_bank_grouping():
    a = diversity_cases(bank_fixture(), "screen", "clause")
    b = diversity_cases(bank_fixture(), "extended", "clause")
    assert len(a) == 48 and len(b) == 144
    assert not {c.source for c in a} & {c.source for c in b}
    assert set(Counter(c.source for c in a).values()) == {3}
    assert len({c.case_id for c in a + b}) == 192
    bank = bank_fixture()
    bank["groups"][1]["stories"][0]["clause"] = bank["groups"][0]["stories"][0]["clause"]
    with pytest.raises(ValueError, match="duplicate"):
        diversity_cases(bank, "screen", "clause")


def fixture_run():
    probes = cases("simple", "screen")
    g = probes[0]
    manifest = {
        "plan_sha256": "id",
        "suite_sha256": "suite-id",
        "suite": "s",
        "profile": "p",
        "difficulty": "simple",
        "split": "screen",
        "cases": [{"id": c.case_id, "reference": asdict(c)} for c in probes],
    }
    report = {
        "identity": "id",
        "suite_sha256": "suite-id",
        "schema": "s",
        "profile": "p",
        "target": {"model": "private-model"},
        "grades": [
            {
                "case_id": g.case_id,
                "adapted": json.dumps({"paraphrase": g.positives[0]}),
                "elapsed_ms": 10,
            }
        ],
    }
    return manifest, report


def test_blind_review_consensus_and_missing_denominator():
    packet, index = prepare([fixture_run()])
    assert "private-model" not in json.dumps(packet)
    assert "controls" not in packet
    candidate = index["runs"][0]["attempts"][0]["review_id"]

    def reviewer(name, relation="equivalent"):
        return {
            "reviewer_id": name,
            "packet_sha256": index["packet_sha256"],
            "ratings": [{"review_id": candidate, "relation": relation, "fluent": True}],
        }

    result = score(packet, index, [reviewer("one"), reviewer("two")])["runs"][0]
    assert result["planned"] == 6
    assert result["outcomes"] == {"accepted": 1, "unscored": 5}
    assert result["accepted_fraction_bounds"] == [1 / 6, 1]
    assert result["efficiency"]["input_tokens"]["sum_known"] is None
    result = score(packet, index, [reviewer("one"), reviewer("two", "neither")])["runs"][0]
    assert result["outcomes"]["unresolved"] == 1
    with pytest.raises(ValueError, match="repeated"):
        score(packet, index, [reviewer("one"), reviewer("one")])
    with pytest.raises(ValueError, match="at least two|At least two"):
        score(packet, index, [reviewer("one")])
