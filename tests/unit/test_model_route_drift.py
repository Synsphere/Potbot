"""Window ordering, provenance, missingness and isolation of comparisons."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.model_route_drift import (
    DriftObservation,
    DriftWindows,
    route_drift_report,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
SPLIT = START + timedelta(days=1)
END = SPLIT + timedelta(days=1)
WINDOWS = DriftWindows(START, SPLIT, END, END + timedelta(hours=1))


def sample(key: str, time: datetime, **observations) -> DriftObservation:
    return replace(
        DriftObservation(
            decision_id=key,
            allocated_at=time,
            epoch=1,
            input_bytes=1000,
            outcome_sha256="a" * 64,
            state="succeeded",
            refused=False,
            schema_valid=True,
            latency_ms=100,
            cost_microunits=5,
            cost_origin="provider_reported",
            verdict="acceptable",
            evaluator_sha256="b" * 64,
        ),
        **observations,
    )


def report(rows):
    return route_drift_report({"policy_id": "example"}, WINDOWS, rows, minimum=2)


def metrics(result, group=0):
    return {metric["metric"]: metric for metric in result["cohorts"][group]["metrics"]}


def test_report_is_stable_and_detects_only_observed_adverse_changes():
    prior = [sample(f"prior-{index}", START) for index in range(3)]
    after = [
        sample(
            f"current-{index}",
            SPLIT,
            latency_ms=190,
            cost_microunits=7,
            refused=True,
            schema_valid=False,
            verdict="regression",
        )
        for index in range(3)
    ]
    result = report(after + prior)
    assert result == report(prior + after)
    assert result["sha256"] == content_hash({k: v for k, v in result.items() if k != "sha256"})
    assert result["baseline_allocations"] == result["current_allocations"] == 3
    assert result["workload_mix_changed"] is False
    found = metrics(result)
    assert found["dispatch_to_terminal_p95_ms"]["current"]["value"] == 190
    assert found["settled_cost_p95_microunits"]["current"]["value"] == 7
    for name in (
        "dispatch_to_terminal_p95_ms",
        "settled_cost_p95_microunits",
        "refusal_rate_bps",
        "schema_failure_rate_bps",
        "independent_regression_rate_bps",
    ):
        assert found[name]["finding"] == "investigate_increase"
    assert found["terminal_error_rate_bps"]["finding"] == "threshold_not_crossed"
    assert [row["decision_id"] for row in result["evidence"]][:3] == [
        "prior-0",
        "prior-1",
        "prior-2",
    ]


def test_missing_measurements_and_new_sources_cannot_be_compared():
    before = [sample(f"before-{index}", START) for index in range(4)]
    after = [
        sample("new-a", SPLIT, cost_origin="measured", evaluator_sha256="c" * 64),
        sample("new-b", SPLIT, cost_origin="measured", evaluator_sha256="c" * 64),
        DriftObservation("unknown-one", SPLIT, 1, 1000),
        DriftObservation("unknown-two", SPLIT, 1, 1000),
    ]
    result = report(before + after)
    found = metrics(result)
    assert result["cohorts"][0]["current_terminal_states"] == {
        "succeeded": 2,
        "unobserved": 2,
    }
    assert found["terminal_error_rate_bps"]["finding"] == "insufficient_evidence"
    assert found["settled_cost_p95_microunits"]["finding"] == "incomparable_sources"
    assert found["independent_regression_rate_bps"]["finding"] == "incomparable_sources"


def test_changed_epoch_and_input_mix_are_visible_without_pooling():
    baseline = [sample(f"prior-{index}", START) for index in range(2)]
    current = [
        sample("new-size", SPLIT, input_bytes=8192),
        sample("new-epoch", SPLIT, epoch=2),
    ]
    result = report(baseline + current)
    assert result["workload_mix_changed"] is True
    assert len(result["cohorts"]) == 3
    assert all(
        metric["finding"] != "investigate_increase"
        for cohort in result["cohorts"]
        for metric in cohort["metrics"]
    )


def test_distinct_half_open_historical_windows_are_required():
    previous = sample("before", START)
    with pytest.raises(InvalidInputError):
        report([previous, previous])
    with pytest.raises(InvalidInputError):
        report([sample("outside", END)])
    with pytest.raises(InvalidInputError):
        DriftWindows(START, SPLIT, END + timedelta(hours=1), END)
    with pytest.raises(InvalidInputError):
        DriftWindows(START.replace(tzinfo=None), SPLIT, END, END)
    with pytest.raises(InvalidInputError):
        route_drift_report({}, WINDOWS, [previous], minimum=1)
