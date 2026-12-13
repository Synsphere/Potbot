"""Expected wait decisions on a synthetic serial queue."""

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.idle_preload import IdleDemandHistory, NetWait, WaitEstimate
from potbot.evaluation.model_residency import Footprint, Snapshot


def trial(gaps, *, cost=0, minimum=0, margin=0, seq="ababa", enabled=True):
    time = [0]
    pool = {"a": 10}
    queue = [False]
    history = IdleDemandHistory(
        {n: Footprint(10, 100, 1) for n in "ab"},
        clock_ms=lambda: time[0],
        pending=lambda: queue[0],
        margin_percent=margin,
        net_wait=NetWait(cost, minimum) if enabled else None,
    )
    for k in seq:
        history.record(k)
    for gap in gaps:
        history.idle()
        time[0] += gap
        history.arrival()
    history.idle()
    hooks = dict(
        allowed=frozenset("b"),
        reserve_bytes=5,
        budget_bytes=25,
        inspect=lambda: Snapshot(40, pool),
        load=lambda k: pool.update({k: 10}),
        unload=pool.pop,
    )
    return history, time, pool, queue, hooks


def test_partial_progress_can_win_without_full_fit():
    h, _, pool, _, hooks = trial([40] * 5)
    timing = h.timing()
    assert timing.estimate == WaitEstimate(0.75, 30, 15, 15) and timing.sufficient == 0
    assert h.preload(**hooks).ready and pool == {"a": 10, "b": 10}
    assert h.preload(**hooks).reason == "already_attempted"
    old = trial([40] * 5, enabled=False)[0].timing()
    assert old.reason == "short_window" and old.estimate is None


@pytest.mark.parametrize("opts", [dict(cost=60), dict(minimum=15), dict(margin=60)])
def test_zero_or_threshold_tie_withheld(opts):
    h, _, pool, _, hooks = trial([40] * 5, **opts)
    assert h.preload(**hooks).reason == "insufficient_saving" and pool == {"a": 10}


def test_penalty_only_on_overlapping_misses():
    h, *_ = trial([40, 40, 100, 150, 200], cost=20)
    assert h.timing().estimate == WaitEstimate(0.75, 57, 8, 49)


def test_elapsed_and_weak_evidence():
    h, t, _, _, _ = trial([20, 60, 60, 60, 60, 60])
    t[0] += 20
    assert h.timing().estimate == WaitEstimate(0.75, 30, 15, 15)
    t[0] += 40
    assert h.timing().estimate is None
    assert trial([10] * 4)[0].timing().reason == "insufficient_history"
    assert trial([100] * 5, seq="aaba")[0].timing().reason == "withheld"


def test_more_observed_hits_change_break_even():
    assert trial([20] * 5)[0].timing().reason == "insufficient_saving"
    assert trial([20] * 5, seq="ab" * 8 + "a")[0].timing().reason == "ready"


@pytest.mark.parametrize("block", ["time", "queue", "permission", "ram"])
def test_preload_still_obeys_guards(block):
    h, t, pool, q, hooks = trial([40] * 5)

    def inspect():
        if block == "time":
            t[0] += 18
        if block == "queue":
            q[0] = True
        return Snapshot(40, pool)

    hooks["inspect"] = inspect
    if block == "permission":
        hooks["allowed"] = frozenset()
    if block == "ram":
        hooks["budget_bytes"] = 15
    assert not h.preload(**hooks).ready
    assert pool == {"a": 10}


@pytest.mark.parametrize(
    "opts", [dict(cost=True), dict(cost=-1), dict(minimum=-1), dict(minimum=1.5)]
)
def test_invalid_options(opts):
    with pytest.raises(InvalidInputError):
        trial([], **opts)
