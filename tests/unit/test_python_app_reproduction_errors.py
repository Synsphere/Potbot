from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from potbot.evaluation.full_benchmark import run_episode
from potbot.evaluation.python_app_replay import PythonAppReplay

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "examples/python-app-benchmark/catalog.json").read_text())
pytestmark = pytest.mark.skipif(
    os.name != "posix" or not Path("/usr/bin/bwrap").exists(),
    reason="requires native protected execution",
)


def test_early_exit_is_an_observed_reproduction_error(tmp_path):
    row = next(row for row in CATALOG["cases"] if row["case_id"] == "P09")
    session = PythonAppReplay(row, tmp_path / "reproduction")
    try:
        (session.path / "taskapp/store.py").write_text("raise SystemExit(0)\n")
        response = session.call("reproduce_failure", {})
        assert response["observation"]["status"] == "error"
        assert response["observation"]["native"]["exit_code"] == 0
        assert not session.state["reproduced"]
        assert session.calls[-1].status == "error"
    finally:
        assert session.close()["owned_fixture_closed"]


def test_unchanged_failed_tests_stop_without_exhausting_all_calls(tmp_path):
    row = next(row for row in CATALOG["cases"] if row["case_id"] == "P09")

    def factory(row, directory, corpus):
        session = PythonAppReplay(row, directory)
        (session.path / "taskapp/store.py").write_text("raise SystemExit(0)\n")
        return session

    def repeat(messages, seed):
        return {
            "choices": [
                {
                    "message": {
                        "content": '{"operation":"reproduce_failure","arguments":{},"plan":["reproduce_failure"]}'
                    }
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    result = run_episode(
        row=row,
        catalog=CATALOG,
        corpus={},
        directory=tmp_path / "repeat",
        model_id="authored-negative-control",
        revision="fixture-only",
        interface="raw",
        trial=1,
        generate=repeat,
        session_factory=factory,
    )
    assert result["terminal"] == "repeated_without_progress"
    assert len(result["tool_receipts"]) == 4
    assert not result["assessment"]["verified_expected_outcome"]
    assert json.loads((tmp_path / "repeat/cleanup.json").read_text())["owned_fixture_closed"]
