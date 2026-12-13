from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoutingTargets,
    observe_case,
)
from potbot.evaluation.routing_replay import replay_routes
from potbot.evaluation.selector_profiles import profile_packets


def record(m, c, text):
    return observe_case(
        model=m,
        case=c,
        variant="generic",
        trial=1,
        retain_response=True,
        generate=lambda t, p: Generation(text, 5, 3, 1, None, t.model),
    )


@pytest.fixture
def panel():
    models = [
        ModelTarget(
            n,
            n,
            "loopback_openai",
            ("coding", "triage"),
            "pin",
            base_url="http://127.0.0.1:11435/v1",
            tier=t,
        )
        for n, t in (("big", "large"), ("mini", "micro"))
    ]

    def case(i, d):
        return RoleCase(
            str(i), "coding", f"task {i}", "exact_text", "yes", "development", {"difficulty": d}
        )

    history = [case(i, "simple" if i < 4 else "complex") for i in range(8)]
    answers = [
        record(m, c, "yes" if m.id == "big" or i < 4 else "no")
        for m in models
        for i, c in enumerate(history)
    ]
    questions = [case(8, "simple"), case(9, "complex"), case(10, "simple")]
    calls = []
    for c in questions:
        prior = [p for p in history if p.context == c.context]
        plain, profile = profile_packets(
            c, models, prior, [r for r in answers if r.case_id in {p.id for p in prior}]
        )
        for m in models:
            calls.extend(
                [
                    record(m, c, "yes" if m.id == "big" else "no"),
                    record(m, plain, '{"model_id":"mini"}'),
                    record(m, profile, '{"model_id":"big"}' if m.id == "mini" else "bad"),
                ]
            )
    return dict(
        models=models,
        history=history,
        answers=answers,
        questions=questions,
        calls=calls,
        load_ms={"mini": 10, "big": 100},
    )


def test_replay_counts_selector_returns_and_reuses_residency(panel):
    result = replay_routes(**panel)
    assert result["threshold"]["withheld"] == 3 and result["threshold"]["loads"] == 0
    assert result["diagnostic"]["choices"] == ["mini", "big", "mini"]
    assert result["diagnostic"]["estimated_ms"] == 135
    s = result["strategies"]["mini"]
    assert s["profile"]["switches"] == 5 and s["profile"]["estimated_ms"] == 360
    assert s["profile"]["correct"] == 3 and s["profile"]["tokens"] == 24
    assert s["plain"]["estimated_ms"] == 40 and s["plain"]["correct"] == 0
    bad = result["strategies"]["big"]["profile"]
    assert bad["invalid"] == 3 and bad["estimated_ms"] == 115 and bad["tokens"] == 12
    assert not result["automatically_promoted"]


def test_targets_and_initial_model_are_explicit(panel):
    r = replay_routes(**panel, targets=RoutingTargets(simple=51, complex=52), resident="mini")
    assert r["threshold"]["choices"] == ["mini", None, "mini"]
    assert r["threshold"]["estimated_ms"] == 10
    assert r["diagnostic"]["estimated_ms"] == 125


def test_order_changes_only_switch_cost(panel):
    a, b, c = panel["questions"]
    panel["questions"] = [a, c, b]
    r = replay_routes(**panel)
    assert r["diagnostic"]["switches"] == 1 and r["diagnostic"]["estimated_ms"] == 125
    assert r["diagnostic"]["correct"] == 1


@pytest.mark.parametrize(
    "issue",
    [
        "duplicate",
        "regraded",
        "missing",
        "time",
        "tokens",
        "prompt",
        "pin",
        "cost",
        "resident",
        "held",
        "changed",
        "tamper",
        "trial",
    ],
)
def test_replay_refuses_unreliable_inputs(panel, issue):
    rows = panel["calls"]
    if issue == "duplicate":
        rows[1] = rows[0]
    elif issue == "regraded":
        rows[0] = replace(rows[0], score=0)
    elif issue == "missing":
        rows.pop()
    elif issue == "time":
        rows[2] = replace(rows[2], elapsed_ms=None)
    elif issue == "tokens":
        rows[3] = replace(rows[3], output_tokens=-1)
    elif issue == "prompt":
        rows[1] = replace(rows[1], prompt_sha256="a" * 64)
    elif issue == "pin":
        rows[2] = replace(rows[2], revision="other")
    elif issue == "cost":
        panel["load_ms"]["mini"] = True
    elif issue == "resident":
        panel["resident"] = "other"
    elif issue == "held":
        panel["questions"][0] = replace(panel["questions"][0], split="holdout")
    elif issue == "changed":
        panel["answers"][0] = replace(panel["answers"][0], score=0)
    elif issue == "tamper":
        rows[2] = replace(rows[2], response="altered")
    elif issue == "trial":
        rows[2] = replace(rows[2], trial=2)
    with pytest.raises(InvalidInputError):
        replay_routes(**panel)


def test_two_slots_avoid_reloads_for_alternating_workers(panel):
    cold = replay_routes(**panel, capacity=2)
    diag = cold["diagnostic"]
    assert (diag["loads"], diag["switches"], diag["evictions"], diag["estimated_ms"]) == (
        2,
        2,
        0,
        125,
    )
    assert diag["final_residents"] == ["big", "mini"]
    warm = replay_routes(**panel, capacity=2, resident=("big", "mini"))
    assert warm["diagnostic"]["estimated_ms"] == 15
    assert warm["threshold"]["withheld"] == 3
    profile = warm["strategies"]["mini"]["profile"]
    # Mini is already active at the first of six alternating calls.
    assert profile["switches"] == 5 and profile["loads"] == 0 and profile["call_ms"] == 30
    assert cold["strategies"]["mini"]["profile"]["loads"] == 2


def test_one_slot_evicts_on_miss_and_skips_invalid_worker(panel):
    r = replay_routes(**panel, resident="big")
    assert r["diagnostic"]["evictions"] == 3
    bad = r["strategies"]["big"]["profile"]
    assert bad["invalid"] == 3 and bad["final_residents"] == ["big"] and bad["loads"] == 0


def test_warm_preference_cannot_override_smaller_tier_or_reliability(panel):
    r = replay_routes(**panel, resident="big", targets=RoutingTargets(simple=50, complex=52))
    assert r["threshold"]["choices"] == ["mini", None, "mini"]
    assert r["threshold"]["loads"] == 1


def test_equal_tier_reuses_resident_only_if_eligible(panel):
    # Regenerate paired prompts to bind the changed tier.
    panel["models"][0] = replace(panel["models"][0], tier="micro")
    panel["answers"] = [replace(r, tier="micro") for r in panel["answers"]]
    calls = []
    for q in panel["questions"]:
        prior = [c for c in panel["history"] if c.context == q.context]
        packets = profile_packets(
            q,
            panel["models"],
            prior,
            [r for r in panel["answers"] if r.case_id in {c.id for c in prior}],
        )
        for m in panel["models"]:
            calls.extend(record(m, c, "yes") for c in (q, *packets))
    panel["calls"] = calls
    r = replay_routes(**panel, resident="mini", targets=RoutingTargets(simple=50, complex=50))
    assert r["threshold"]["choices"] == ["mini", "big", "big"]
    assert r["threshold"]["loads"] == 1


@pytest.mark.parametrize(
    "capacity,resident",
    [
        (0, None),
        (True, None),
        (3, None),
        (1, ("big", "mini")),
        (2, ("mini", "mini")),
        (2, ("missing",)),
        (2, ["mini"]),
        (1, ("",)),
    ],
)
def test_reject_impossible_residency(panel, capacity, resident):
    with pytest.raises(InvalidInputError):
        replay_routes(**panel, capacity=capacity, resident=resident)


def test_two_slot_eviction_uses_declared_reload_cost_and_age(panel):
    extra = replace(panel["models"][1], id="other", model="other")
    panel["models"].append(extra)
    panel["answers"].extend(record(extra, c, "no") for c in panel["history"])
    panel["load_ms"]["other"] = 25
    calls = []
    for q in panel["questions"]:
        prior = [c for c in panel["history"] if c.context == q.context]
        packets = profile_packets(
            q,
            panel["models"],
            prior,
            [r for r in panel["answers"] if r.case_id in {c.id for c in prior}],
        )
        for m in panel["models"]:
            calls.extend(record(m, c, "yes") for c in (q, *packets))
    panel.update(calls=calls, capacity=2, resident=("big", "other"))
    lru = replay_routes(**panel)["diagnostic"]
    cheap = replay_routes(**panel, eviction="cheapest_reload")["diagnostic"]
    assert lru["choices"] == cheap["choices"] == ["mini", "big", "mini"]
    assert lru["load_ms"] == 110 and cheap["load_ms"] == 10
    panel["load_ms"]["other"] = 100
    # The first tie evicts big, then mini becomes the cheapest victim.
    assert replay_routes(**panel, eviction="cheapest_reload")["diagnostic"]["load_ms"] == 120
    panel["load_ms"]["mini"] = 100
    lru = replay_routes(**panel)["diagnostic"]
    assert replay_routes(**panel, eviction="cheapest_reload")["diagnostic"] == lru
    with pytest.raises(InvalidInputError):
        replay_routes(**panel, eviction="unknown")
