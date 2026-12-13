"""Matched development-only escalation, with no reference or route leakage."""

from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoutingTargets,
    observe_case,
    prompt_for_case,
)
from potbot.evaluation.routing_replay import replay_routes
from potbot.evaluation.selector_profiles import escalation_packets, profile_packets

PREFIX = "Choose the Python fix. "
VARIANT = "selector_json_v1"


def record(model, case, answer):
    return observe_case(
        model=model,
        case=case,
        variant=VARIANT if case.role == "triage" else "generic",
        trial=1,
        retain_response=True,
        generate=lambda t, p: Generation(answer, 5, 7, 1, None, t.model),
    )


def panel(count=4, difficulty="complex"):
    models = [
        ModelTarget(
            name,
            name,
            "loopback_ollama_v1",
            ("coding", "triage"),
            "sha256:" + "a" * 64,
            base_url="http://127.0.0.1:11435/api",
            tier=tier,
        )
        for name, tier in [("big", "large"), ("micro", "micro"), ("mid", "small")]
    ]
    q = RoleCase(
        "new",
        "coding",
        PREFIX + "fresh",
        "exact_text",
        "unseen",
        "development",
        {"difficulty": difficulty},
    )
    history = [
        replace(q, task=PREFIX + f"old problem {i}", id=str(i), expected="private")
        for i in range(count)
    ]
    answers = [
        record(m, c, "wrong" if m.id == "micro" and c.id == "0" else "private")
        for c in history
        for m in models
    ]
    return q, models, history, answers


def test_same_history_in_both_treatments_without_leaking_labels_or_forcing_a_choice():
    q, models, history, answers = panel()
    packets = escalation_packets(q, models, history, answers, task_prefix=PREFIX)
    assert packets[:2] == profile_packets(q, models, history, answers)
    assert packets == escalation_packets(
        replace(q, expected="other"), models, history, answers[::-1], task_prefix=PREFIX
    )
    plain, profile, guided = packets
    assert "prior_results" not in plain.context
    assert profile.context["prior_results"] == guided.context["prior_results"]
    assert "escalation_v1" not in profile.context
    assert guided.context["escalation_v1"]["resource_order"] == ["micro", "mid", "big"]
    assert not any(guided.context["escalation_v1"]["meets_target"].values())
    assert "offline comparison only" in guided.task
    prompts = [prompt_for_case("big", c, VARIANT) for c in packets]
    assert len({p.identity for p in prompts}) == 3
    assert all(p.worker_ids == ("big", "micro", "mid") for p in prompts)
    for p in prompts:
        assert not any(x in p.user for x in ("old problem", "private", "wrong", "unseen"))


@pytest.mark.parametrize(
    ("difficulty", "targets", "expected"),
    [
        ("simple", RoutingTargets(), []),
        ("standard", RoutingTargets(), []),
        ("complex", RoutingTargets(), ["mid", "big"]),
        ("complex", RoutingTargets(complex=91), []),
        ("standard", RoutingTargets(standard=90), ["mid", "big"]),
    ],
)
def test_unrounded_evidence_bound_and_configurable_target(difficulty, targets, expected):
    *_, guided = escalation_packets(*panel(35, difficulty), task_prefix=PREFIX, targets=targets)
    evidence = guided.context["escalation_v1"]
    assert evidence["target_percent"] == targets.target(difficulty)
    assert [m for m, ok in evidence["meets_target"].items() if ok] == expected
    assert ("Skip smaller workers" in guided.task) == bool(expected)


@pytest.mark.parametrize(
    "issue", ["blank", "family", "grader", "duplicate", "other_trial", "tokens", "tier", "score"]
)
def test_reject_unmatched_or_unmeasured_history(issue):
    q, ms, h, rows = panel()
    prefix = PREFIX
    if issue == "blank":
        prefix = " "
    elif issue == "family":
        q = replace(q, task="Compute a number")
    elif issue == "grader":
        q = replace(q, grader="json_subset", expected={"x": 1})
    elif issue == "duplicate":
        q = replace(q, task=PREFIX + "old  problem  1")
    elif issue == "other_trial":
        rows[0] = replace(rows[0], trial=2)
    elif issue == "tokens":
        rows[0] = replace(rows[0], input_tokens=None)
    elif issue == "tier":
        ms[0] = replace(ms[0], tier="unknown")
        rows = [replace(r, tier="unknown") if r.model_id == "big" else r for r in rows]
    elif issue == "score":
        rows[0] = replace(rows[0], score=0)
    with pytest.raises(InvalidInputError):
        escalation_packets(q, ms, h, rows, task_prefix=prefix)


@pytest.mark.parametrize("count", [4, 35])
def test_replay_separates_advice_from_threshold_and_counts_both_calls(count):
    q, models, history, answers = panel(count)
    plain, profile, guided = escalation_packets(q, models, history, answers, task_prefix=PREFIX)
    calls = [
        record(m, c, text)
        for m in models
        for c, text in [
            (q, "unseen" if m.id != "micro" else "failed"),
            (plain, '{"model_id":"micro"}'),
            (profile, '{"model_id":"micro"}'),
            (guided, "invalid" if m.id == "mid" else '{"model_id":"big"}'),
        ]
    ]
    inputs = (models, history, answers, [q], calls)
    opts = dict(
        load_ms={m.id: 100 for m in models}, selector_variant=VARIANT, escalation_task_prefix=PREFIX
    )
    result = replay_routes(*inputs, **opts)
    assert not result["automatically_promoted"]
    assert result["threshold"]["choices"] == (["mid"] if count == 35 else [None])
    assert result["diagnostic"]["choices"] == ["mid"]
    assert result["diagnostic"]["tokens"] == 8
    small = result["strategies"]["micro"]
    assert small["profile"]["correct"] == small["plain"]["correct"] == 0
    assert small["escalation"]["correct"] == 1 and small["escalation"]["tokens"] == 16
    assert small["escalation"]["switches"] == 1 and small["escalation"]["estimated_ms"] == 210
    invalid = result["strategies"]["mid"]["escalation"]
    assert invalid["invalid"] == 1 and invalid["tokens"] == 8
    with pytest.raises(InvalidInputError):
        replay_routes(*inputs, **opts, targets=RoutingTargets(complex=91))
    with pytest.raises(InvalidInputError):
        replay_routes(*inputs, **{**opts, "escalation_task_prefix": None})
    calls[3] = replace(calls[3], prompt_sha256=calls[2].prompt_sha256)
    with pytest.raises(InvalidInputError):
        replay_routes(*inputs, **opts)
