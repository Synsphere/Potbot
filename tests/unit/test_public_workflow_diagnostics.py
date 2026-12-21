"""Matched public receipts distinguish bad answers, failures and missing coverage."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.public_workflow_cases import SOURCE_CASES_SHA256, build_cases
from potbot.evaluation.public_workflow_diagnostics import compare_public_workflow_runs

CASES = build_cases()
MODEL = {"test:left": "a" * 64, "test:right": "b" * 64}
CLI = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_agentic_models.py"


def _plan(path: Path, digest: str = SOURCE_CASES_SHA256) -> None:
    path.mkdir()
    (path / "plan.json").write_text(
        json.dumps(
            {
                "case_source_digest": digest,
                "cases_per_model": 157,
                "screen_cases_per_model": 12,
                "models": {
                    name: {"digest": pin, "think_flag": False} for name, pin in MODEL.items()
                },
                "options": {
                    "num_ctx": 2048,
                    "num_gpu": 0,
                    "num_predict": 256,
                    "num_thread": 2,
                    "seed": 839,
                    "temperature": 0,
                },
                "mode": "fixture",
                "viability_gate": "fixture",
                "pid": 45,
            }
        ),
        encoding="utf-8",
    )


def _row(name: str, index: int, kind: str) -> dict[str, Any]:
    case = CASES[index]
    outcome = {
        "model": name,
        "manifest": MODEL[name],
        "index": index,
        "case": case["id"],
        "category": case["category"],
        "phase": "screen",
        "pass": kind == "correct",
        "status": "completed",
        "cold_load": index == 0,
        "latency_s": 12.5 if index == 0 else 1.5,
    }
    if kind == "transport":
        return {**outcome, "status": "error", "error": "HTTPStatusError", "http_status": 429}
    if kind == "execution":
        return {**outcome, "status": "error", "error": "RuntimeError", "http_status": None}
    return {
        **outcome,
        "size_vram": 0,
        "finish": "length" if kind == "truncated" else "stop",
        "truncated": kind == "truncated",
        "escaped_thinking": False,
        "output_tokens": 8,
        "input_tokens": 40,
        "load_seconds": 0.2,
        "generation_seconds": 0.6,
        "valid_answer": kind in {"correct", "wrong"},
    }


def _results(path: Path, rows: list[dict[str, Any]], tail: str = "") -> None:
    (path / "results.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows) + tail,
        encoding="utf-8",
    )


def test_exact_matched_outcomes_observed_metrics_and_partial_tail(tmp_path: Path) -> None:
    path = tmp_path / "run"
    _plan(path)
    left = ["correct", "wrong", "truncated", "transport", "execution", "invalid", "correct"]
    right = ["correct", "correct", "wrong", "correct", "invalid", "correct"]
    rows = [_row("test:left", i, k) for i, k in enumerate(left)] + [
        _row("test:right", i, k) for i, k in enumerate(right)
    ]
    partial = '{"model":"test:right","incomplete"'
    _results(path, rows, tail=partial)
    report = compare_public_workflow_runs(path, "test:left", path, "test:right")
    assert report["common_attempted_cases"] == 6
    assert report["common_scored_responses"] == 4
    assert report["common_attempts_without_two_responses"] == 2
    assert report["paired_correctness"] == {
        "both_correct": 1,
        "left_only_correct": 0,
        "right_only_correct": 2,
        "neither_correct": 1,
    }
    left = report["left"]
    assert left["attempted"] == 7 and left["missing"] == 150
    assert (
        left["valid_wrong"]
        == left["truncated"]
        == left["execution_error"]
        == left["transport_error"]
        == 1
    )
    assert left["invalid_answer"] == 1
    assert left["ignored_uncommitted_tail"] is True
    assert left["observed_performance"]["cold"] == {"observed_count": 1, "median_seconds": 12.5}
    assert left["observed_performance"]["warm"] == {"observed_count": 4, "median_seconds": 1.5}
    assert left["observed_performance"]["cpu_residency"] == {
        "observed_count": 5,
        "observed_vram_bytes": 0,
    }
    assert partial not in json.dumps(report)


@pytest.mark.parametrize(
    "failure", ["duplicate", "manifest", "case", "payload", "bad-json", "digest"]
)
def test_reject_malformed_or_unmatched_receipts(tmp_path: Path, failure: str) -> None:
    left = tmp_path / "x"
    right = tmp_path / "y"
    _plan(left)
    _plan(right, "c" * 64 if failure == "digest" else SOURCE_CASES_SHA256)
    first = _row("test:left", 0, "correct")
    rows = [first]
    tail = ""
    if failure == "duplicate":
        rows.append(first.copy())
    elif failure == "manifest":
        first["manifest"] = "c" * 64
    elif failure == "case":
        first["case"] = "unrelated"
    elif failure == "payload":
        first["prompt"] = "Do not permit access to answer payloads"
    elif failure == "bad-json":
        tail = '{"ok":1,"ok":2}\n'
    _results(left, rows, tail=tail)
    _results(right, [_row("test:right", 0, "correct")])
    with pytest.raises(InvalidInputError):
        compare_public_workflow_runs(left, "test:left", right, "test:right")


def test_missing_receipts_are_missing_not_failures_and_no_phantom_stats(tmp_path: Path) -> None:
    path = tmp_path / "planned"
    _plan(path)
    out = compare_public_workflow_runs(path, "test:left", path, "test:right")
    assert out["common_scored_responses"] == 0
    assert out["left"]["missing"] == 157
    assert "observed_performance" not in out["left"]
    assert out["left"]["transport_error"] == 0


def test_real_cli_emits_only_validated_aggregate(tmp_path: Path) -> None:
    path = tmp_path / "local"
    _plan(path)
    _results(path, [_row("test:left", 0, "correct"), _row("test:right", 0, "wrong")])
    receipt = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "compare-public-workflow-runs",
            "--schema",
            "samba-ollama-v1",
            "--left-run",
            str(path),
            "--left-model",
            "test:left",
            "--right-run",
            str(path),
            "--right-model",
            "test:right",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert receipt.returncode == 0, receipt.stderr
    report = json.loads(receipt.stdout)
    assert report["paired_correctness"]["left_only_correct"] == 1
    assert report["network_started"] is False and report["qualified"] is False
    assert str(path) not in receipt.stdout
    assert CASES[0]["prompt"] not in receipt.stdout
