import json
from pathlib import Path

import pytest

from potbot.domain.errors import StateMismatchError
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.evaluation.steering_runner import run_steering_model

ROOT = Path(__file__).resolve().parents[2]


def test_dispatch_is_retained_before_call_and_authored_control_is_complete(tmp_path):
    suite = RoleSuite.from_dict(
        json.loads((ROOT / "examples/steering-benchmark/suite.json").read_text())
    )
    directory = tmp_path / "steering"
    cases = {case.id: case for case in suite.cases}

    def authored_control(messages, seed, schema):
        # This deliberately authored transport is a runner control, never model evidence.
        last = json.loads((directory / "journal.jsonl").read_text().splitlines()[-1])
        assert last["phase"] == "possibly_dispatched"
        assert last["messages"] == messages and last["seed"] == seed
        assert len(schema["json_schema"]["schema"]["properties"]["next_operation"]["enum"]) == 2
        return {
            "model": "control",
            "choices": [{"message": {"content": json.dumps(cases[last["case_id"]].expected)}}],
        }

    result = run_steering_model(
        directory=directory,
        suite=suite,
        model_id="authored-control",
        revision="fixture",
        served_alias="control",
        generate=authored_control,
    )
    assert result["complete"] and result["observations"] == result["strict_correct"] == 192
    assert not result["production_qualified"]
    assert len((directory / "journal.jsonl").read_text().splitlines()) == 384


def test_mismatched_model_stops_without_retry_and_retains_dispatch(tmp_path):
    suite = RoleSuite.from_dict(
        json.loads((ROOT / "examples/steering-benchmark/suite.json").read_text())
    )
    directory = tmp_path / "steering"
    called = []

    def wrong_model(messages, seed, schema):
        called.append(seed)
        return {"model": "wrong"}

    with pytest.raises(StateMismatchError, match="identity"):
        run_steering_model(
            directory=directory,
            suite=suite,
            model_id="control",
            revision="fixture",
            served_alias="expected",
            generate=wrong_model,
        )
    assert len(called) == 1 and not (directory / "summary.json").exists()
    events = [json.loads(line) for line in (directory / "journal.jsonl").read_text().splitlines()]
    assert [event["phase"] for event in events] == [
        "possibly_dispatched",
        "dispatch_requires_reconciliation",
    ]

    assert events[-1]["observed_response"] == {"model": "wrong"}
