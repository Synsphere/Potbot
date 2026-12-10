"""Regression cases for routing evidence and model-specific research input."""

import json
from dataclasses import replace
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.controller.reasoning_step_selection import (
    WORKFLOW_STEP,
    TaskGrade,
    choose_configuration,
    step_scope,
    workload_digest,
)
from potbot.domain.errors import InvalidInputError
from potbot.domain.jobs import MAX_SAFE_INTEGER
from potbot.models.prompt_compiler import compile_reasoning_prompt
from potbot.models.research_step import (
    RESEARCH_EXCERPT,
    RESEARCH_FACTS,
    RESEARCH_SUBJECTS,
    subject_evidence,
)


def grade(case, passed=True, cost=None):
    return TaskGrade(uuid4(), uuid4(), passed, case, case, cost)


def select(first, other, *, workload="new", available=lambda *_: True):
    return choose_configuration(
        ["primary", "alt"],
        {"primary": first, "alt": other},
        {"role": "critic"},
        {"primary": "first-review", "alt": "second-review"},
        workload,
        available,
    )


def test_signed_preference_applies_without_history_and_yields_to_a_fact_failure():
    proof = {"study_sha256": "a" * 64, "audit_sha256": "b" * 64}

    def compare(alt):
        return choose_configuration(
            ["primary", "alt"],
            {"primary": [], "alt": alt},
            {"role": "synthesizer"},
            {},
            "fresh",
            lambda *_: pytest.fail("Selecting existing evidence should not open a trial"),
            protected_study=("alt", proof),
        )

    choice, learning = compare([])
    assert choice == "alt" and learning["reason"] == "signed_protected_study"
    assert learning["protected_study"] == proof
    choice, learning = compare([grade("fresh", passed=False)])
    assert choice == "primary" and learning["reason"] == "declared_order"


def test_only_two_current_failures_trigger_a_trial_and_two_current_passes_confirm_it():
    one, two = grade("x", False), grade("y", False)
    for first in ([], [one], [one, grade("y")]):
        assert select(first, [grade("a"), grade("b")])[0] == "primary"
    candidate, first_trial = select([one, two], [])
    assert candidate == "alt" and first_trial["reason"] == "comparison_trial"
    confirmed = grade("c")
    _, second_trial = select([one, two], [confirmed])
    assert first_trial["trial_scope"] == second_trial["trial_scope"]
    assert first_trial["trial_key"] != second_trial["trial_key"]
    assert select([one, two], [], available=lambda *_: False)[1]["reason"] == "no_new_comparison"
    assert select([one, two], [one])[0] == "primary"
    assert select([one, two], [confirmed, grade("d")])[1]["reason"] == "verified_alternative"


def test_repeated_paid_input_can_supply_two_distinct_comparisons_and_use_a_cheaper_route():
    first = [grade("x", cost=18), grade("y", cost=19)]
    for rows, workload in ((first, "z"), (first[:1], "x"), ([grade("x"), grade("y")], "x")):
        assert select(rows, [], workload=workload)[1]["reason"] == "declared_order"
    assert select(first, [], workload="x")[1]["reason"] == "repeated_input_trial"
    assert select(first, [], workload="x", available=lambda *_: False)[0] == "primary"
    x, y = grade("x", cost=0), grade("y", cost=12)
    assert select(first, [x], workload="x")[1]["reason"] == "declared_order"
    assert select(first, [x], workload="y")[1]["reason"] == "repeated_input_trial"
    selected, learning = select(first, [x, y])
    assert selected == "alt" and learning["usage_comparison"] == {
        "matched_inputs": 2,
        "metric": "money_microunits",
        "first_total": 37,
        "selected_total": 12,
    }


def test_reported_token_savings_require_compatible_estimates_and_yield_to_billed_costs():
    first = [replace(grade(k), reported_tokens=15, estimated_microunits=18) for k in ("x", "y")]
    other = [replace(grade(k), reported_tokens=9, estimated_microunits=12) for k in ("x", "y")]
    assert select(first, [], workload="x")[1]["reason"] == "repeated_input_trial"
    receipt = select(first, other)[1]
    assert receipt["reason"] == "lower_reported_tokens"
    assert receipt["usage_comparison"] == {
        "matched_inputs": 2,
        "metric": "provider_tokens",
        "first_total": 30,
        "selected_total": 18,
    }
    for changes in (
        {"estimated_microunits": 19},
        {"reported_tokens": None},
        {"estimated_microunits": None},
        {"reported_tokens": 15},
        {"cost_microunits": 12},
    ):
        assert select(first, [replace(other[0], **changes), other[1]])[0] == "primary"


def test_missing_mixed_or_nonindependent_costs_cannot_change_the_configuration():
    first = [grade("x", cost=18), grade("y", cost=18)]
    x, y = grade("x", cost=12), grade("y", cost=12)
    for other in (
        [x],
        [x, replace(y, input_sha256="different")],
        [x, replace(y, cost_microunits=None)],
        [x, replace(y, cost_microunits=18)],
        [x, replace(y, cost_microunits=19)],
        [x, replace(y, passed=False)],
        [x, replace(y, episode_id=first[0].episode_id)],
        [x, replace(y, episode_id=x.episode_id)],
        [x, replace(y, input_sha256="x")],
        [replace(x, cost_microunits=None), x, y],
    ):
        assert select(first, other)[0] == "primary"
    assert (
        select([replace(first[0], cost_microunits=MAX_SAFE_INTEGER), first[1]], [x, y])[0]
        == "primary"
    )
    assert select([*first, grade("z", False)], [x, y])[0] == "primary"


def test_workflow_and_skill_revisions_role_and_limits_scope_the_grades():
    request = {"job_type": "model.generate", "input": {"max_tokens": 120}}
    plan = {
        "task": "Collect a venue record",
        "constraints": [],
        "evidence": [],
        "stages": [
            {"role": role, "request": request}
            for role in ("hypothesis_generator", "critic", "synthesizer")
        ],
    }
    stamp = {
        "schema": WORKFLOW_STEP,
        "workflow_revision": "a" * 64,
        "skill_revision": "b" * 64,
        "step_id": "venue",
    }

    def scope(stamp, **updates):
        return step_scope(plan | {"workflow_step": stamp} | updates, 2)

    assert scope(stamp) == scope(stamp, task="Collect another venue record")
    assert scope(stamp) != scope(stamp | {"skill_revision": "c" * 64})
    assert scope(stamp) != scope(stamp, constraints=["require primary sources"])
    assert step_scope(plan, 0) != step_scope(plan | {"task": "another workflow"}, 0)
    assert scope(stamp) != scope(
        stamp,
        stages=[
            *plan["stages"][:2],
            {"role": "synthesizer", "request": request | {"input": {"max_tokens": 90}}},
        ],
    )
    assert workload_digest(plan) != workload_digest(plan | {"evidence": [{"source": "new"}]})
    with pytest.raises(InvalidInputError):
        scope(stamp | {"skill_revision": "latest"})
    assert step_scope(plan | {"evidence": [stamp]}, 2)["workflow"] is None
    with pytest.raises(InvalidInputError):
        scope(stamp | {"unexpected": "metadata"})


def test_saved_research_sources_keep_their_text_and_match_only_named_subjects():
    suite = (
        Path(__file__).resolve().parents[2]
        / "examples/agentic-benchmark/research-source-judgments.json"
    )
    cases = json.loads(suite.read_bytes())["cases"]
    subjects = {
        "P1": ["booked"],
        "P2": ["provisional"],
        "L1": ["completed"],
        "L2": ["streamed"],
        "T1": ["amber", "sand"],
        "T2": ["teal"],
        "M1": ["wave"],
        "M2": ["reed", "hill"],
    }
    expected = [["provisional"], ["completed"], ["amber", "teal"], ["wave"]]
    for case, focus in zip(cases, expected, strict=True):
        data = case["context"]
        sources = data["sources"]
        records = (
            {"schema": RESEARCH_FACTS, "facts": data["research_facts"]},
            *(
                {"schema": RESEARCH_EXCERPT, **source, "subjects": subjects[source["id"]]}
                for source in sources
            ),
        )

        compile_case = partial(
            compile_reasoning_prompt,
            model="research-fixture",
            role="synthesizer",
            task=case["task"],
            evidence=records,
        )
        old, new = compile_case(), compile_case(context_profile=RESEARCH_SUBJECTS)
        assert old.identity != new.identity
        assert "matching_subjects" not in old.user
        payload = json.loads(new.user.split("JSON data):\n", 1)[1])["evidence"]
        facts = payload[0]["facts"]
        assert facts.get("most_frequent_labels", facts.get("lowest_cost_ids")) == focus
        for projected, original in zip(payload[1:], sources, strict=True):
            assert (projected["id"], projected["quote"]) == (original["id"], original["quote"])
            assert projected["matching_subjects"] == [
                s for s in subjects[original["id"]] if s in focus
            ]


def test_ties_empty_samples_and_competing_or_untagged_sources_stay_visible():
    def observations(values):
        return {
            "schema": RESEARCH_FACTS,
            "facts": {"kind": "counts", "labels": ["a", "b"], "values": values},
        }

    quote = {
        "schema": RESEARCH_EXCERPT,
        "id": "A",
        "subjects": ["a"],
        "quote": "A describes a different policy.",
    }
    other = {"id": "C", "quote": "A conflicting untagged source."}
    assert subject_evidence((observations([]), quote))[0]["facts"]["most_frequent_labels"] == []
    tied = subject_evidence((observations(["a", "b"]), quote, other))
    assert tied[0]["facts"]["most_frequent_labels"] == ["a", "b"] and tied[2] == other
    assert (
        "matching_subjects"
        not in subject_evidence((observations(["a"]), observations(["b"]), quote))[2]
    )
    with pytest.raises(InvalidInputError):
        subject_evidence((quote, quote | {"quote": "Competing text for the same ID."}))
    for bad in (
        quote | {"subjects": ["a", "a"]},
        quote | {"subjects": [""]},
        quote | {"matching_subjects": ["b"]},
        quote | {"quote": "x" * 2049},
    ):
        with pytest.raises(InvalidInputError):
            subject_evidence((observations(["a"]), bad))
