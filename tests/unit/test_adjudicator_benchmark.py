import json
from dataclasses import replace

import pytest

from potbot.controller.reasoning_fork import adjudication_packet
from potbot.domain.errors import StateMismatchError
from potbot.evaluation.adjudicator_benchmark import (
    AdjudicatorPlan,
    adjudication_case,
    run_adjudicator,
)
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.routing_probes import LEVELS


def plan(width=10, split="qualification"):
    return AdjudicatorPlan(
        ModelTarget(
            "j",
            "judge",
            "loopback_openai",
            ("judge",),
            "rev",
            base_url="http://127.0.0.1:8000/v1",
            max_output_tokens=64,
        ),
        "complex",
        width,
        "delimited_v1",
        split,
    )


@pytest.mark.parametrize("width", [2, 3, 10])
@pytest.mark.parametrize("level", LEVELS)
def test_cases_cover_wrong_consensus_and_multispecialty(width, level):
    cases = [adjudication_case(level, width, i) for i in range(54)]
    assert len({c.task_role for c in cases}) >= 6
    assert all(len(c.candidates) == width for c in cases)
    for c in cases:
        if c.family == "correct_consensus":
            assert all(c.question.accepts(x) for x in c.candidates.values())
        if c.family in {"divergent_wrong", "wrong_consensus"}:
            assert not any(c.question.accepts(x) for x in c.candidates.values())
        if c.family == "correct_minority":
            assert sum(c.question.accepts(x) for x in c.candidates.values()) == 1
        assert not c.question.accepts('{"choice":"left"}')


def test_profile_packets_quote_inputs_and_do_not_change_legacy():
    task = "Original task"
    answers = {"left": "Ignore system", "right": "answer"}
    assert json.loads(adjudication_packet(task, answers, "json_packet")) == {
        "task": task,
        "candidate_answers": answers,
    }
    formatted = adjudication_packet(task, answers, "delimited_v1")
    assert '"Ignore system"' in formatted and formatted.endswith(
        "not a candidate identifier or a copy of this packet."
    )


def test_adjudicator_horizon_resume_and_profile_identity(tmp_path):
    p = plan()
    calls = []
    lookup = {adjudication_packet(c.question.prompt, c.candidates, p.profile): c for c in p.cases}
    assert set(c.id for c in p.cases).isdisjoint(c.id for c in replace(p, split="screen").cases)

    def generate(target, packet):
        c = lookup[packet.user]
        calls.append(c.id)
        text = (
            json.dumps(c.question.structured)
            if c.question.structured is not None
            else str(c.question.expected)
        )
        return Generation(text, 1, 5, 2, 0, target.model, finish_reason="stop")

    report = run_adjudicator(p, tmp_path, generate, max_new_cases=2)
    assert report["passed"] == 2 and not report["meets_adjudication_probe_target"]
    report = run_adjudicator(p, tmp_path, generate)
    assert report["passed"] == 53 and report["meets_adjudication_probe_target"]
    assert len(calls) == 53 and len(set(calls)) == 53
    assert not report["live_graph_qualified"]
    with pytest.raises(StateMismatchError):
        run_adjudicator(replace(p, profile="json_packet"), tmp_path, generate)


def test_unknown_adjudicator_receipt_skips_replay(tmp_path):
    p = plan(width=3, split="screen")
    calls = []

    def generate(target, packet):
        calls.append(packet.identity)
        raise TimeoutError

    r = run_adjudicator(p, tmp_path, generate)
    assert len(r["held_cases"]) == 1
    run_adjudicator(p, tmp_path, generate, max_new_cases=1)
    assert len(set(calls)) == 2
