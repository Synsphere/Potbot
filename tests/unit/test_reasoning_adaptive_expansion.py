"""Evidence-guided recursive expansion obeys parentage and execution bounds."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.controller.reasoning_tree import ReasoningTree
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.models.providers.contracts import ProviderAPIError


def _hypothesis(name: str) -> str:
    return json.dumps({"hypotheses": [{"hypothesis": name, "assumptions": [], "questions": []}]})


def _critique(prompt: str) -> str:
    packet = json.loads(prompt.split("JSON data):\n", 1)[1])
    return json.dumps(
        {
            "evaluations": [
                {
                    "node_id": branch["node_id"],
                    "relevance": 4,
                    "evidence_alignment": 1,
                    "falsification_risk": 1,
                    "uncertainty": 1,
                    "recommendation": "keep",
                    "rationale": "This hypothesis needs a discriminating test",
                    "issues": [],
                    "tests": [],
                }
                for branch in packet["context"]["branches"]
            ]
        }
    )


def test_expansion_is_bounded_and_retains_parent_node(tmp_path: Path) -> None:
    context = WorkspaceContext(uuid4(), uuid4())
    generator_calls = []
    rounds = []

    def model(model, system, prompt, options, on_text, run_id, cancelled):
        packet = json.loads(prompt.split("JSON data):\n", 1)[1])
        if "'hypotheses'" in system:
            round_index = packet["context"].get("round", 0)
            generator_calls.append(round_index)
            text = (
                _hypothesis("Refine with a second test")
                if round_index
                else _hypothesis("Initial hypothesis")
            )
        elif "'evaluations'" in system:
            text = _critique(prompt)
        else:
            text = "Evidence is insufficient for final verification"
        return text, {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}, "stop"

    runner = ReasoningInvestigator(root=tmp_path, max_rounds=2)
    result = runner.run(
        context=context,
        run_id=uuid4().hex,
        task="Find causes",
        system="",
        models=[{"provider": "openai", "model": "test-model"}],
        options={"max_output_tokens": 512},
        invoke=model,
        on_text=lambda text: None,
        emit=lambda event, **fields: rounds.append(event),
    )
    assert 1 in generator_calls
    tree = ReasoningTree.load(result.tree_path)
    investigations = [node for node in tree.nodes.values() if node.role == "investigator"]
    assert len(investigations) == 2
    assert any(node.parent_id in {n.id for n in investigations} for node in investigations)
    assert "reasoning.branches.expanded" in rounds
    assert result.invocations <= 8


@pytest.mark.parametrize("finish", ["length", "stop"])
def test_invalid_optional_expansion_retains_accounted_failure_and_qualified_synthesis(
    tmp_path: Path, finish: str
) -> None:
    actor = WorkspaceContext(uuid4(), uuid4())
    generator = {"provider": "openai", "model": "generator"}
    synthesizer = {"provider": "openai", "model": "synthesizer"}
    events, published, calls = [], [], []
    measured = {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}

    def select(role, _payload):
        return [synthesizer] if role == "synthesizer" else [generator]

    def invoke(model, system, prompt, options, on_text, run_id, cancelled):
        role = options["_reasoning_role"]
        calls.append(role)
        packet = json.loads(prompt.split("JSON data):\n", 1)[1])["context"]
        if role == "hypothesis_generator":
            if "round" in packet:
                # Even an otherwise valid JSON prefix is unusable on truncation.
                output = _hypothesis("Rejected refinement") if finish == "length" else "bad JSON"
                on_text(output)
                return output, measured, finish
            output = _hypothesis("Initial hypothesis")
        elif role == "critic":
            output = _critique(prompt)
        else:
            assert model == synthesizer
            assert "Rejected refinement" not in prompt and "bad JSON" not in prompt
            assert "Initial hypothesis" in prompt
            output = "Only the initial investigation is available."
        return output, measured, "stop"

    result = ReasoningInvestigator(root=tmp_path, max_rounds=3).run(
        context=actor,
        run_id=uuid4().hex,
        task="Investigate a test case",
        system="",
        models=[generator],
        options={"max_output_tokens": 1024},
        invoke=invoke,
        on_text=published.append,
        emit=lambda event, **fields: events.append((event, fields)),
        route_node=select,
    )
    tree = ReasoningTree.load(result.tree_path)
    assert tree.run_status == "completed"
    rejected = [n for n in tree.nodes.values() if n.state == "rejected"]
    assert len(rejected) == 1
    assert rejected[0].role == "hypothesis_generator"
    assert rejected[0].parent_id is not None
    assert tree.nodes[rejected[0].parent_id].assessment is not None
    assert result.invocations == len(calls) == 5
    assert result.usage["total_tokens"] == len(calls) * 30
    assert published == [result.text]
    assert any(event == "reasoning.branches.expansion_skipped" for event, _ in events)


@pytest.mark.parametrize("failure", ["initial", "critic", "uncertain", "synthesis"])
def test_mandatory_and_uncertain_failures_still_block_publication(
    tmp_path: Path, failure: str
) -> None:
    actor = WorkspaceContext(uuid4(), uuid4())
    model = {"provider": "openai", "model": "qualified"}
    measured = {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
    published, events = [], []

    def invoke(_model, system, prompt, options, on_text, run_id, cancelled):
        role = options["_reasoning_role"]
        packet = json.loads(prompt.split("JSON data):\n", 1)[1])["context"]
        if role == "hypothesis_generator" and "round" not in packet:
            return (
                ("bad JSON" if failure == "initial" else _hypothesis("Initial hypothesis")),
                measured,
                "stop",
            )
        if role == "hypothesis_generator":
            if failure == "uncertain":
                raise ProviderAPIError("transport_lost", dispatched=None)
            return "truncated", measured, "length"
        if role == "critic":
            return ("bad JSON" if failure == "critic" else _critique(prompt)), measured, "stop"
        assert failure == "synthesis"
        return "truncated synthesis", measured, "length"

    error = ProviderAPIError if failure == "uncertain" else InvalidInputError
    with pytest.raises(error):
        ReasoningInvestigator(root=tmp_path, max_rounds=2).run(
            context=actor,
            run_id=uuid4().hex,
            task="Investigate a test case",
            system="",
            models=[model],
            options={"max_output_tokens": 512},
            invoke=invoke,
            on_text=published.append,
            emit=lambda event, **fields: events.append(event),
            route_node=lambda role, payload: [model],
        )
    assert not published
    assert ("reasoning.branches.expansion_skipped" in events) == (failure == "synthesis")
