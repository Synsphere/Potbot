import json
from collections import Counter

import pytest

from potbot.evaluation.lexical_confusion_probes import REVERSE, lexical_cases, lexical_diagnostics
from potbot.evaluation.paraphrase_probes import TIERS
from potbot.evaluation.semantic_probes import RELATIONS


@pytest.mark.parametrize("tier", TIERS)
def test_lexical_balanced_reversed_and_disjoint(tier):
    a, b = lexical_cases(tier, "screen"), lexical_cases(tier, "extended")
    assert not {c.source for c in a} & {c.source for c in b}
    for cases in (a, b):
        assert len(cases) == 10
        assert Counter(c.relation for c in cases) == {r: 2 for r in RELATIONS}
        index = {c.case_id: c for c in cases}
        for case in cases:
            other = index[case.case_id[:-1] + str(1 - int(case.case_id[-1]))]
            assert case.source == other.candidate
            assert case.candidate == other.source
            assert case.relation == REVERSE[other.relation]
            assert case.case_id not in case.prompt
            assert case.outcome(json.dumps({"relation": case.relation})) == "correct"
            assert case.outcome('{"relation":"uncertain"}') == "needs_review"
            assert case.outcome('{"relation":"wrong"}') == "invalid_format"


def test_diagnostics_keeps_unanswered_and_inconsistent_directions():
    probes = {c.case_id: c for c in lexical_cases("simple", "screen")}
    grades = [
        {"case_id": c.case_id, "outcome": "correct", "predicted_relation": c.relation}
        for c in probes.values()
    ]
    out = lexical_diagnostics(probes, grades)
    assert (
        out["pairs_planned"] == out["pairs_both_correct"] == out["pairs_direction_consistent"] == 5
    )
    assert sum(sum(v.values()) for v in out["categories"].values()) == 10
    directional = next(g for g in grades if g["predicted_relation"] == "forward_only")
    directional.update(outcome="meaning_changed", predicted_relation="reverse_only")
    out = lexical_diagnostics(probes, grades)
    assert out["pairs_both_correct"] == out["pairs_direction_consistent"] == 4
    out = lexical_diagnostics(probes, grades[:1])
    assert out["pairs_both_definite"] == 0
    assert sum(v.get("unscored", 0) for v in out["categories"].values()) == 9
    with pytest.raises(ValueError):
        lexical_diagnostics(probes, grades + grades[:1])


def test_bad_tier_or_split():
    with pytest.raises(ValueError):
        lexical_cases("unknown", "screen")
    with pytest.raises(ValueError):
        lexical_cases("simple", "unknown")
