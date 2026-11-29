"""Compare disjoint windows of retained model-route evidence."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash

MAX_DECISIONS = 1000
RATE_THRESHOLD_BPS = 1000
RELATIVE_THRESHOLD_BPS = 2000


@dataclass(frozen=True, slots=True)
class DriftWindows:
    start: datetime
    split: datetime
    end: datetime
    as_of: datetime

    def __post_init__(self) -> None:
        for name in ("start", "split", "end", "as_of"):
            value = getattr(self, name)
            if not isinstance(value, datetime) or value.utcoffset() is None:
                raise InvalidInputError("Route drift requires timezone-aware timestamps")
            object.__setattr__(self, name, value.astimezone(UTC))
        duration = self.split - self.start
        if not (
            timedelta(hours=1) <= duration <= timedelta(days=30)
            and self.end - self.split == duration
            and self.end <= self.as_of <= datetime.now(UTC)
        ):
            raise InvalidInputError(
                "Route drift requires adjacent equal windows of one hour to 30 days and a historical evidence cutoff"
            )


@dataclass(frozen=True, slots=True)
class DriftObservation:
    decision_id: str
    allocated_at: datetime
    epoch: int
    input_bytes: int
    outcome_sha256: str | None = None
    compiled_prompt_sha256: str | None = None
    state: str | None = None
    refused: bool | None = None
    schema_valid: bool | None = None
    latency_ms: int | None = None
    cost_microunits: int | None = None
    cost_origin: str | None = None
    cost_receipt_id: str | None = None
    verdict: str | None = None
    review_sha256: str | None = None
    evaluator_sha256: str | None = None


def _band(size: int) -> str:
    if size < 2048:
        return "under_2_kib"
    if size < 8192:
        return "2_to_8_kib"
    return "8_kib_or_more"


def _rate(values: list[bool]) -> int:
    return 10000 * sum(values) // len(values)


def _tail(values: list[int]) -> int:
    return sorted(values)[(95 * len(values) + 99) // 100 - 1]


def _series(
    rows: Sequence[DriftObservation],
    name: str,
    values: Callable[[DriftObservation], int | bool | None],
    aggregate: Callable[[Any], int],
    *,
    origin: Callable[[DriftObservation], str | None] | None = None,
) -> tuple[dict[str, Any], set[str]]:
    known = [(row, value) for row in rows if (value := values(row)) is not None]
    origins = {origin(row) or "unknown" for row, _ in known} if origin else set()
    return (
        {
            "metric": name,
            "value": aggregate([value for _, value in known]) if known else None,
            "samples": len(known),
            "observations": len(rows),
            "sources": sorted(origins),
        },
        origins,
    )


def _compare(
    prior: tuple[dict[str, Any], set[str]],
    current: tuple[dict[str, Any], set[str]],
    minimum: int,
    *,
    relative: bool,
) -> dict[str, Any]:
    before, before_sources = prior
    after, after_sources = current
    threshold = RELATIVE_THRESHOLD_BPS if relative else RATE_THRESHOLD_BPS
    if before_sources != after_sources or len(before_sources) > 1:
        finding = "incomparable_sources"
    elif any(
        item["samples"] < minimum or item["samples"] * 5 < item["observations"] * 4
        for item in (before, after)
    ):
        finding = "insufficient_evidence"
    else:
        old, new = before["value"], after["value"]
        crossed = (
            new > old and (new - old) * 10000 >= old * threshold
            if relative
            else new - old >= threshold
        )
        finding = "investigate_increase" if crossed else "threshold_not_crossed"
    return {
        "metric": before["metric"],
        "finding": finding,
        "threshold_bps": threshold,
        "threshold_basis": "relative" if relative else "absolute",
        "baseline": before,
        "current": after,
    }


def _cohort(
    previous: list[DriftObservation], current: list[DriftObservation], minimum: int
) -> dict[str, Any]:
    specs = (
        (
            "terminal_error_rate_bps",
            lambda r: r.state == "failed" if r.state else None,
            _rate,
            None,
        ),
        (
            "indeterminate_rate_bps",
            lambda r: r.state == "indeterminate" if r.state else None,
            _rate,
            None,
        ),
        ("refusal_rate_bps", lambda r: r.refused, _rate, None),
        (
            "schema_failure_rate_bps",
            lambda r: not r.schema_valid if r.schema_valid is not None else None,
            _rate,
            None,
        ),
        ("dispatch_to_terminal_p95_ms", lambda r: r.latency_ms, _tail, None),
        (
            "settled_cost_p95_microunits",
            lambda r: r.cost_microunits,
            _tail,
            lambda r: r.cost_origin,
        ),
        (
            "independent_regression_rate_bps",
            lambda r: (
                r.verdict == "regression" if r.verdict in {"acceptable", "regression"} else None
            ),
            _rate,
            lambda r: r.evaluator_sha256,
        ),
    )
    return {
        "metrics": [
            _compare(
                _series(previous, name, values, aggregate, origin=origin),
                _series(current, name, values, aggregate, origin=origin),
                minimum,
                relative=aggregate is _tail,
            )
            for name, values, aggregate, origin in specs
        ],
        "baseline_terminal_states": dict(Counter(row.state or "unobserved" for row in previous)),
        "current_terminal_states": dict(Counter(row.state or "unobserved" for row in current)),
    }


def route_drift_report(
    source: dict[str, Any],
    windows: DriftWindows,
    rows: Sequence[DriftObservation],
    *,
    minimum: int,
) -> dict[str, Any]:
    if (
        type(minimum) is not int
        or not 2 <= minimum <= 100
        or len(rows) > MAX_DECISIONS
        or len({row.decision_id for row in rows}) != len(rows)
        or any(not windows.start <= row.allocated_at < windows.end for row in rows)
    ):
        raise InvalidInputError(
            "Route drift requires a complete, bounded inventory of distinct decisions"
        )
    groups: dict[tuple[int, str], tuple[list[DriftObservation], list[DriftObservation]]] = (
        defaultdict(lambda: ([], []))
    )
    for row in rows:
        group = groups[(row.epoch, _band(row.input_bytes))]
        group[int(row.allocated_at >= windows.split)].append(row)
    cohorts = [
        {
            "route_epoch": epoch,
            "input_size_band": band,
            "baseline_allocations": len(previous),
            "current_allocations": len(current),
            **_cohort(previous, current, minimum),
        }
        for (epoch, band), (previous, current) in sorted(groups.items())
    ]
    evidence = [
        {
            "decision_id": row.decision_id,
            "allocated_at": row.allocated_at.astimezone(UTC).isoformat(),
            "route_epoch": row.epoch,
            "input_size_band": _band(row.input_bytes),
            "outcome_sha256": row.outcome_sha256,
            "compiled_prompt_sha256": row.compiled_prompt_sha256,
            "review_sha256": row.review_sha256,
            "cost_receipt_id": row.cost_receipt_id,
        }
        for row in sorted(rows, key=lambda row: (row.allocated_at, row.decision_id))
    ]
    earlier = sum(row.allocated_at < windows.split for row in rows)
    recent = len(rows) - earlier
    report = {
        "schema": "potbot-route-drift-report/v1",
        "source": source,
        "windows": {
            name: getattr(windows, name).isoformat() for name in ("start", "split", "end", "as_of")
        },
        "minimum_metric_samples": minimum,
        "baseline_allocations": earlier,
        "current_allocations": recent,
        "workload_mix_changed": any(
            abs(cohort["baseline_allocations"] * recent - cohort["current_allocations"] * earlier)
            * 10000
            >= RATE_THRESHOLD_BPS * earlier * recent
            for cohort in cohorts
        )
        if earlier >= minimum and recent >= minimum
        else None,
        "cohorts": cohorts,
        "evidence": evidence,
        "advisory": True,
    }
    return {**report, "sha256": content_hash(report)}
