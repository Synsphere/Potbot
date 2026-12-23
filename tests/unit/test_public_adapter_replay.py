import json

import pytest

from potbot.domain.errors import StateMismatchError
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.public_adapter_replay import ReplayPlan, run_replay, wire
from potbot.evaluation.public_workflow_cases import (
    SOURCE_CASES_SHA256,
    prepare_public_workflow_suite,
)


def target():
    return ModelTarget(
        "qwen",
        "Qwen2.5-Coder-1.5B",
        "loopback_openai",
        ("coding",),
        "test-pin",
        base_url="http://127.0.0.1:8000/v1",
    )


def test_replay_preserves_original_task_and_never_exposes_reference(tmp_path):
    plan = ReplayPlan(target(), "qwen2-coder-native-v1", ("workflow",))
    all_cases = prepare_public_workflow_suite().cases
    first = next(c for c in all_cases if c.id == "workflow-01")
    p = wire(plan.target, plan.profile, first.task)
    assert p.user.startswith(first.task)
    assert 'properties":{"answer":{}}' in p.user
    assert '"answer":"export"' not in p.user
    seen = []

    def generate(_, prompt):
        seen.append(prompt)
        answer = '{"answer":"export"}'
        if "matching" in prompt.user:
            answer = "```json\n" + answer + "\n```"
        return Generation(answer, 1, 1, 1, returned_model=plan.target.model, finish_reason="stop")

    report = run_replay(plan, tmp_path, generate, max_new_cases=1)
    assert report["totals"]["paired"] == 0
    assert report["unstarted_requests"] == 37
    report = run_replay(plan, tmp_path, generate, max_new_cases=1)
    assert len(seen) == 2
    assert report["source_cases_sha256"] == SOURCE_CASES_SHA256
    assert report["totals"] == dict(
        paired=1,
        raw_control=1,
        raw_control_format_only=1,
        adapted_input_strict=0,
        adapted_input_output=1,
        format_recovered=1,
        gains=0,
        regressions=0,
    )
    assert report["development_only"] and not report["live_graph_qualified"]
    assert report == json.loads((tmp_path / "report.json").read_text())
    with pytest.raises(StateMismatchError):
        run_replay(ReplayPlan(target(), plan.profile, ("atomic",)), tmp_path, generate)


@pytest.mark.parametrize(
    "response,finish",
    [
        ('{"answer":"export","answer":"export"}', "stop"),
        ('{"answer":"export","other":1}', "stop"),
        ('Here is your answer: {"answer":"export"}', "stop"),
        ('```json\n{"answer":"export"}\n```', "length"),
        ('{"answer":["export"]}', "stop"),
    ],
)
def test_never_repairs_semantics_or_truncation(tmp_path, response, finish):
    plan = ReplayPlan(target(), "qwen2-coder-native-v1", ("workflow",))

    def generate(_, prompt):
        return Generation(response, 1, 1, 1, returned_model=plan.target.model, finish_reason=finish)

    report = run_replay(plan, tmp_path, generate, max_new_cases=2)
    assert report["totals"]["adapted_input_output"] == 0


def test_ambiguous_dispatch_is_never_repeated(tmp_path):
    plan = ReplayPlan(target(), "qwen2-coder-native-v1", ("workflow",))

    def fail(*_):
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        run_replay(plan, tmp_path, fail)
    report = run_replay(
        plan,
        tmp_path,
        lambda *_: Generation(
            '{"answer":"export"}', 1, 1, 1, returned_model=plan.target.model, finish_reason="stop"
        ),
        max_new_cases=1,
    )
    assert report["held_requests"] == [["workflow-01", "raw-v1"]]
    assert report["totals"]["paired"] == 0
