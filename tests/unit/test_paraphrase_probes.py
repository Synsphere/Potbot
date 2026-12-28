"""Authored controls, not measured model quality."""

import json

import pytest

from potbot.evaluation.paraphrase_probes import TIERS, cases, normalize


@pytest.mark.parametrize("tier", TIERS)
def test_paraphrase_controls(tier):
    screen, extended = cases(tier, "screen"), cases(tier, "extended")
    assert len(screen) == 12
    assert len(extended) == 72
    assert not {c.source for c in screen} & {c.source for c in extended}
    for group in (screen, extended):
        assert len({c.case_id for c in group}) == len(group)
        for gen, rec in zip(group[::2], group[1::2], strict=True):
            assert gen.source == rec.source
            assert gen.mode == "generation" and rec.mode == "recognition"
            assert {normalize(p) for p in gen.positives}.isdisjoint(
                normalize(p) for p in gen.negatives
            )
            for p in gen.positives:
                assert gen.outcome(json.dumps({"paraphrase": p})) == "correct"
                assert p not in gen.prompt
            for p in gen.negatives:
                assert gen.outcome(json.dumps({"paraphrase": p})) == "meaning_changed"
            assert gen.outcome(json.dumps({"paraphrase": gen.source.upper()})) == "copied"
            assert gen.outcome('{"paraphrase":"A novel wording."}') == "needs_review"
            assert gen.outcome('{"paraphrase":"a","paraphrase":"b"}') == "invalid_format"
            assert gen.outcome('{"paraphrase":"a","extra":1}') == "invalid_format"
            assert gen.outcome('{"paraphrase":42}') == "invalid_format"
            for label in "ABCD":
                assert rec.outcome(json.dumps({"choice": label})) == (
                    "correct" if label == rec.choice else "meaning_changed"
                )
