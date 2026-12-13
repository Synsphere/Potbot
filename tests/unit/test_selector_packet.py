"""Development and protected trials use identical selector inputs."""

from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleCase, prompt_for_case
from potbot.evaluation.selector_trial import selector_packet


def test_three_way_selection_is_blind_and_keeps_development_split():
    question = RoleCase(
        "q",
        "coding",
        "Compute 5 % 3",
        "exact_text",
        "2",
        "development",
        {"difficulty": "simple", "values": [1]},
    )
    panel = [("a", "first", "micro"), ("b", "second", "small"), ("c", "third", "large")]
    packet = selector_packet(question, panel)
    other = selector_packet(replace(question, expected="secret", split="holdout"), panel)
    assert packet.split == "development" and other.split == "holdout"
    assert prompt_for_case("first", packet, "generic") == prompt_for_case("first", other, "generic")
    assert [x["model_id"] for x in packet.context["preference_order"]] == ["a", "b", "c"]
    question.context["values"].append(9)
    assert packet.context["data"]["values"] == [1]
    for bad in (panel[:1], [panel[0], panel[0]]):
        with pytest.raises(InvalidInputError):
            selector_packet(question, bad)
