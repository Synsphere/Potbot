import json
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import permutations

import pytest

from potbot.evaluation.advanced_semantic_probes import (
    CALIBRATION,
    calibration_cases,
    narrative_cases,
    repeat_cases,
)
from potbot.evaluation.blind_evaluator_probes import (
    BLIND,
    digest,
    export_ratings,
    rating,
    review_cases,
)
from potbot.evaluation.device_memory_probe import measure_device
from potbot.evaluation.paraphrase_probes import TIERS
from potbot.evaluation.sampled_loopback import SamplingClient
from potbot.evaluation.semantic_benchmark_matrix import build_plan
from potbot.evaluation.semantic_comparison import calibration_gate, compare
from potbot.evaluation.semantic_probes import RELATIONS, entailment_cases


@pytest.mark.parametrize("tier", TIERS)
def test_calibration_family_split_and_balance(tier):
    a, b = calibration_cases(tier, "screen"), calibration_cases(tier, "extended")
    assert len(a) == len(b) == 15
    assert not {c.source for c in a} & {c.source for c in b}
    assert not {c.source for c in a + b} & {
        c.source for c in entailment_cases(tier, "screen") + entailment_cases(tier, "extended")
    }
    for group in (a, b):
        assert Counter(c.relation for c in group) == {r: 3 for r in RELATIONS}
        for case in group:
            assert case.outcome(json.dumps({"relation": case.relation})) == "correct"
            assert case.outcome('{"relation":"uncertain"}') == "needs_review"


@pytest.mark.parametrize("tier", TIERS)
def test_order_all_valid_topological_orders(tier):
    a, b = narrative_cases(tier, "screen"), narrative_cases(tier, "extended")
    assert not {c.source for c in a} & {c.source for c in b}
    multiple = 0
    for case in a + b:
        counts = Counter()
        for order in permutations(case.labels):
            actual = case.outcome(json.dumps({"order": " ".join(order)}))
            expected = (
                "correct"
                if all(order.index(x) < order.index(y) for x, y in case.edges)
                else "meaning_changed"
            )
            assert actual == expected
            counts[actual] += 1
        assert counts["correct"] > 0
        multiple += counts["correct"] > 1
        assert case.outcome('{"order":"A A A"}') == "invalid_format"
        assert case.outcome('{"order":"uncertain"}') == "needs_review"
    assert multiple > 0


def bank():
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


def test_repeat_identical_prompt_unique_trials_and_matrix():
    source = bank()
    a, b = repeat_cases(source, "screen", "clause"), repeat_cases(source, "extended", "clause")
    assert len(a) == 48 and len(b) == 144
    assert set(Counter(c.prompt for c in a).values()) == {3}
    assert len({c.case_id for c in a + b}) == 192
    target = {"id": "test", "backend": "loopback_openai", "roles": ["synthesis"]}
    assert len(build_plan(target, ["screen", "extended"], source, with_repeats=True)) == 38
    assert (
        len(build_plan({**target, "backend": "hosted"}, ["screen"], source, with_repeats=True))
        == 17
    )
    assert len(build_plan(target, ["screen"], None)) == 15


def test_sampling_client_does_not_mutate_original_or_override_existing_settings():
    class Client:
        def stream(self, method, url, **kwargs):
            return kwargs

    data = {"model": "m", "messages": []}
    proxy = SamplingClient(Client(), 0.7, 4201)
    got = proxy.stream("POST", "http://127.0.0.1:9999/v1/chat/completions", json=data)
    assert got["json"] == {**data, "temperature": 0.7, "seed": 4201}
    assert "seed" not in data
    with pytest.raises(ValueError):
        proxy.stream("POST", "http://127.0.0.1:9999/v1/chat/completions", json={**data, "seed": 0})
    with pytest.raises(ValueError):
        SamplingClient(Client(), float("nan"), 1)


def test_device_samples_report_whole_device_or_unknown_without_repeating_inference():
    snapshots = iter([{"0": 100}, {"0": 200}])
    seen = []
    result, sample = measure_device(
        lambda: seen.append(1) or "reply", lambda: next(snapshots, None)
    )
    assert result == "reply" and seen == [1]
    assert sample["devices"]["0"]["baseline_bytes"] == 100
    assert sample["devices"]["0"]["maximum_observed_bytes"] == 200
    _, unavailable = measure_device(lambda: "reply", lambda: None)
    assert unavailable["devices"] == {} and unavailable["reported_snapshots"] == 0


@dataclass
class Target:
    id: str = "reviewer"
    model: str = "reviewer-model"
    revision: str = "reviewer-revision"


def test_blind_evaluation_exports_ratings_and_blocks_self_review():
    source, candidate = "A cat ran.", "A feline ran."
    rid = digest([source, candidate])
    packet = {
        "schema": "potbot-blind-paraphrase-review-v1",
        "items": [{"review_id": rid, "source": source, "candidate": candidate}],
    }
    private = {
        "schema": "potbot-blind-paraphrase-index-v1",
        "packet_sha256": digest(packet),
        "runs": [
            {
                "target": {
                    "id": "generator",
                    "model": "generator-model",
                    "revision": "generator-revision",
                }
            }
        ],
    }
    cases = review_cases(packet, private, Target())
    assert len(cases) == 1 and "generator-model" not in cases[0].prompt
    assert cases[0].outcome('{"rating":"equivalent|fluent"}') == "needs_review"
    assert rating('{"rating":"equivalent|fluent|extra"}') is None
    report = {
        "schema": BLIND,
        "identity": "run",
        "grades": [{"case_id": rid, "adapted": '{"rating":"equivalent|fluent"}'}],
    }
    assert export_ratings(packet, report)["ratings"] == [
        {"review_id": rid, "relation": "equivalent", "fluent": True}
    ]
    with pytest.raises(ValueError, match="Self-review"):
        review_cases(packet, private, Target(revision="generator-revision"))


def fixture_run(identity, *, partial=False, wrong=False):
    refs = calibration_cases("standard", "extended")
    target = {"model": identity, "max_output_tokens": 384}
    frozen = [{"id": c.case_id, "reference": asdict(c)} for c in refs]
    manifest = {
        "plan_sha256": identity,
        "suite_sha256": digest(frozen),
        "suite": CALIBRATION,
        "profile": "raw-v1",
        "difficulty": "standard",
        "split": "extended",
        "target": target,
        "cases": frozen,
    }
    grades = [
        {
            "case_id": c.case_id,
            "mode": c.mode,
            "outcome": "meaning_changed" if wrong else "correct",
            "elapsed_ms": 10,
            "adapted": json.dumps(
                {"relation": next(r for r in RELATIONS if r != c.relation) if wrong else c.relation}
            ),
        }
        for c in (refs[:1] if partial else refs)
    ]
    report = {
        "identity": identity,
        "suite_sha256": manifest["suite_sha256"],
        "schema": CALIBRATION,
        "profile": "raw-v1",
        "tier": "standard",
        "split": "extended",
        "target": target,
        "grades": grades,
        "scored": len(grades),
        "horizon": len(refs),
    }
    return manifest, report


def test_matched_report_and_advisory_gate_preserve_missing_groups():
    a, b, c = fixture_run("a"), fixture_run("b", wrong=True), fixture_run("c", partial=True)
    out = compare([a, b, c])
    assert out["runs"][0]["modes"]["entailment"]["correct_fraction_bounds"] == [1, 1]
    assert out["matched"][0]["mean_group_difference"] == 1
    assert out["matched"][1]["matched_complete_groups"] == 0
    assert out["runs"][2]["modes"]["entailment"]["correct_fraction_bounds"] == [1 / 15, 1]
    candidates = calibration_gate([a, b, c], 0.9, 3)["candidates"]
    assert [r["passes_operator_screen"] for r in candidates] == [True, False, False]
    assert all(not r["qualified"] for r in candidates)
    with pytest.raises(ValueError, match="Duplicate"):
        compare([a, a])
