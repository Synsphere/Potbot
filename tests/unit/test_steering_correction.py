"""Correction cases are advisory and never alter steering timing or grant training."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from potbot.controller import steering_correction
from potbot.controller.steering_triage import classify_steering, split_steering
from potbot.evaluation.offline_model_qualifications import _wilson


@pytest.mark.parametrize(
    "text",
    [
        "Your conclusion is wrong; the receipt is pending.",
        "You incorrectly assumed the transfer succeeded.",
        "You misunderstood my original request.",
        "That's not what I meant.",
        "You missed my original requirement.",
        "Your decision ignored the evidence.",
        "You chose the wrong model for this task.",
        "You did not follow my original instruction.",
    ],
)
def test_explicit_correction_flag_without_interrupt(text):
    result = classify_steering(text)
    assert result.correction and result.correction.flagged
    assert not result.interrupt_requested
    assert result.correction.to_dict()["verified_fault"] is False
    assert result.correction.to_dict()["training_eligible"] is False


@pytest.mark.parametrize(
    "text",
    [
        "I have changed my mind; use a different renderer.",
        "Please stop now.",
        'The example says "Your conclusion is wrong."',
        "`Your conclusion is wrong`",
        "I do not think your conclusion is wrong.",
        "Could your conclusion be wrong?",
        "Your conclusion was correct; continue.",
        "The software implementation has an error.",
    ],
)
def test_distinguish_corrections_from_other_steering(text):
    assert not any(
        c.classification.correction and c.classification.correction.flagged
        for c in split_steering(text)
    )


def test_mixed_stop_and_correction_still_separate():
    parts = split_steering("Your conclusion is wrong; stop now; add a new report later")
    assert [p.classification.correction.flagged for p in parts] == [True, False, False]
    assert [p.classification.interrupt_requested for p in parts] == [False, True, False]


def test_all_training_candidate_scores_reproduce_and_no_unqualified_checkpoint_is_loaded():
    root = Path(__file__).resolve().parents[2] / "benchmarks"
    for version in range(1, 5):
        evidence = root / f"steering-correction-v{version}"
        report = json.loads((evidence / "report.json").read_text(encoding="utf-8"))
        artifact = json.loads(gzip.decompress((evidence / "checkpoint.json.gz").read_bytes()))
        results = json.loads((evidence / "results.json").read_text(encoding="utf-8"))
        assert report["qualified"] is False and artifact["qualified"] is False
        assert len(results) == 122
        assert all(
            abs(steering_correction.score(row["text"], artifact) - row["score"]) < 1e-9
            for row in results
        )
        for split in ("screen", "qualification"):
            rows = [row for row in results if row["split"] == split]
            assert sum(row["passed"] for row in rows) == report[split]["passed"]
            assert _wilson(sum(row["passed"] for row in rows), len(rows)) == pytest.approx(
                report[split]["wilson_lower_95"]
            )
    assert steering_correction._load() is None
