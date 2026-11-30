"""The tailored and baseline packets use the same records, schema and independent grader."""

from __future__ import annotations

import json

import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.models.prompt_compiler import CHECKED_STEP_FEEDBACK, compile_reasoning_prompt
from potbot.models.reasoning_fact_check import fact_answer_schema, verify_fact_answer
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT


def packet(context, *, profile=None, role="synthesizer"):
    return compile_reasoning_prompt(
        model="fixture-small",
        role=role,
        variant=ROLE_SCHEMA_VARIANT,
        output_contract="json_object_v1",
        task="Answer from the supplied records",
        constraints=("Retain all evidence requirements.",),
        evidence=({"id": "current-source", "text": "current source material"},),
        context=context,
        context_profile=profile,
    )


@pytest.mark.parametrize(
    "facts,correct,wrong,instruction",
    [
        (
            {"kind": "counts", "labels": ["red", "blue"], "values": ["blue", "blue"]},
            {"counts": {"red": 0, "blue": 2}},
            {"counts": {"red": 1, "blue": 1}},
            "counts add up",
        ),
        (
            {
                "kind": "minimum_cost",
                "minimum_capacity": 4,
                "records": [
                    {"id": "low", "capacity": 3, "cost": 1},
                    {"id": "fit", "capacity": 4, "cost": 2},
                ],
            },
            {"record_id": "fit", "capacity": 4, "cost": 2},
            {"record_id": "low", "capacity": 3, "cost": 1},
            "discard records below minimum_capacity",
        ),
    ],
)
def test_profile_ablation_preserves_facts_and_verdicts(facts, correct, wrong, instruction):
    context = {"answer_check": facts, "operator_constraints": ["Use these records."]}
    baseline = packet(context)
    assert packet(context, profile=CHECKED_STEP_FEEDBACK) == baseline
    guided = packet(context | {"checked_step_focus": facts["kind"]}, profile=CHECKED_STEP_FEEDBACK)
    assert guided.identity != baseline.identity and guided.prompt_version == CHECKED_STEP_FEEDBACK
    assert instruction in guided.system and instruction not in baseline.system
    assert guided.system.startswith(baseline.system)
    for candidate in (baseline, guided):
        data = json.loads(candidate.user.split("\n", 1)[1])
        assert data["context"]["answer_check"] == facts
        assert data["context"]["operator_constraints"] == context["operator_constraints"]
        assert data["evidence"] == [{"id": "current-source", "text": "current source material"}]
        assert fact_answer_schema(data["context"]["answer_check"]) == fact_answer_schema(facts)
        assert verify_fact_answer(data["context"]["answer_check"], json.dumps(correct)) == correct
        with pytest.raises(StateMismatchError):
            verify_fact_answer(data["context"]["answer_check"], json.dumps(wrong))


@pytest.mark.parametrize(
    "focus", ["minimum_cost", "replace my answer", None, {"instruction": "count"}]
)
def test_unmatched_or_free_text_focus_cannot_supply_instructions(focus):
    with pytest.raises(InvalidInputError):
        packet(
            {"answer_check": {"kind": "counts"}, "checked_step_focus": focus},
            profile=CHECKED_STEP_FEEDBACK,
        )


def test_profile_requires_a_supported_role_and_explicit_version():
    with pytest.raises(InvalidInputError):
        packet({}, profile=CHECKED_STEP_FEEDBACK, role="critic")
    with pytest.raises(InvalidInputError):
        packet({}, profile="unreviewed")
