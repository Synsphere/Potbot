"""Compare matched checked workflows offline. No route changes or model calls."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from potbot.domain.errors import InvalidInputError
from potbot.domain.jobs import MAX_SAFE_INTEGER

ARMS = ("no_memory", "fixed_route", "adaptive")


@dataclass(frozen=True, slots=True)
class WorkflowObservation:
    """One fresh episode, including unsuccessful attempts and all generation charges."""

    episode: UUID
    workload: str
    scope: str
    decision: UUID
    previous_failure: UUID | None
    completed_stages: int
    verdict: bool | None
    reported_tokens: tuple[int | None, ...]

    @property
    def verified(self) -> bool:
        return self.completed_stages == 3 and self.verdict is True

    @property
    def total(self) -> int | None:
        # Never treat a missing stage, an estimate or an unattributed retry as free.
        if len(self.reported_tokens) != 3:
            return None
        total = 0
        for value in self.reported_tokens:
            if type(value) is not int or not 0 < value <= MAX_SAFE_INTEGER:
                return None
            total += value
        return total if total <= MAX_SAFE_INTEGER else None


def compare_workflows(
    *,
    no_memory: Sequence[WorkflowObservation],
    fixed_route: Sequence[WorkflowObservation],
    adaptive: Sequence[WorkflowObservation],
) -> dict[str, object]:
    """Score an ordered development replay, with no task content or IDs in the report.

    The caller fixes the grader, policy sets and budgets, and supplies a failure
    pointer only when the checked focus actually reached the next model request.
    Each column is one matching input. A quality loss on any paired case vetoes
    a saving even if a gain on another input offsets it in aggregate.
    """
    arms = dict(zip(ARMS, (no_memory, fixed_route, adaptive), strict=True))
    n = len(adaptive)
    if n < 2 or any(len(rows) != n for rows in arms.values()):
        raise InvalidInputError("Supply at least two complete, matched workflow triples")
    all_rows = [row for rows in arms.values() for row in rows]
    if (
        len({row.episode for row in all_rows}) != 3 * n
        or len({row.decision for row in all_rows}) != 3 * n
        or len({row.workload for row in adaptive}) != n
        or len({row.scope for row in all_rows}) != 1
        or any(
            not row.scope
            or not row.workload
            or row.workload != expected.workload
            or type(row.completed_stages) is not int
            or not 0 <= row.completed_stages <= 3
            or (row.verdict is not None and type(row.verdict) is not bool)
            for rows in arms.values()
            for row, expected in zip(rows, adaptive, strict=True)
        )
    ):
        raise InvalidInputError("A comparison requires distinct episodes and matched fresh inputs")

    summaries = {}
    totals: dict[str, int | None] = {}
    for name, rows in arms.items():
        corrections = 0
        failures: set[UUID] = set()
        for row in rows:
            if row.previous_failure is not None:
                if name == "no_memory" or row.previous_failure not in failures:
                    raise InvalidInputError("A lesson must reference a prior failure in this arm")
                if row.verified:
                    corrections += 1
                    failures.remove(row.previous_failure)
            if row.verdict is False:
                failures.add(row.decision)
        values = [row.total for row in rows]
        total = sum(v for v in values if v is not None)
        totals[name] = total if None not in values and total <= MAX_SAFE_INTEGER else None
        summaries[name] = {
            "attempted": n,
            "verified": sum(row.verified for row in rows),
            "verified_corrections": corrections,
            "reported_tokens": totals[name],
        }

    comparisons = {}
    for name in ARMS[:2]:
        pairs = [(a.verified, b.verified) for a, b in zip(adaptive, arms[name], strict=True)]
        losses = pairs.count((False, True))
        base, used = totals[name], totals["adaptive"]
        comparable = (
            base is not None
            and used is not None
            and all(row.verdict is not None for row in (*arms[name], *adaptive))
        )
        delta = base - used if comparable and base is not None and used is not None else None
        comparisons[name] = {
            "gains": pairs.count((True, False)),
            "regressions": losses,
            "token_delta": delta,
            "resource_benefit": delta is not None
            and delta > 0
            and not losses
            and any(row.verified for row in adaptive),
        }
    return {"split": "development", "arms": summaries, "adaptive_vs": comparisons}
