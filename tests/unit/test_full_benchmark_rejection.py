from __future__ import annotations

import json
from pathlib import Path

from potbot.evaluation.full_benchmark import GeneratedResponseRejected, run_episode


def test_native_rejection_is_retained_without_inventing_text_or_usage(tmp_path):
    root = Path(__file__).resolve().parents[2]
    catalog = json.loads((root / "examples/tool-use-benchmark/catalog.json").read_text())

    def reject(messages, seed):
        raise GeneratedResponseRejected("HTTP 400: generated JSON exceeds native parser depth")

    result = run_episode(
        row=catalog["cases"][0],
        catalog=catalog,
        corpus={},
        directory=tmp_path / "episode",
        model_id="rejection-control",
        revision="not-a-model-run",
        interface="raw",
        trial=1,
        generate=reject,
    )
    assert result["terminal"] == "native_response_rejected"
    assert result["generation_requests"] == result["generation_usage_missing"] == 1
    assert result["attempt"]["input_tokens"] is None
    assert result["attempt"]["output_tokens"] is None
    assert result["assessment"]["verified_expected_outcome"] is False
    events = [
        json.loads(line)
        for line in (tmp_path / "episode/model-transcript.jsonl").read_text().splitlines()
    ]
    assert [event["phase"] for event in events] == ["possibly_dispatched", "response_rejected"]
    assert "response" not in events[-1]
    assert (tmp_path / "episode/cleanup.json").exists()
