import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.idle_preload import IdleDemandHistory
from potbot.evaluation.model_residency import Footprint, Snapshot


def fixture(gaps=(), duration=100, **options):
    clock = [0]
    queue = [False]
    pool = {"a": 10}
    h = IdleDemandHistory(
        {n: Footprint(10, duration, 1) for n in "ab"},
        pending=lambda: queue[0],
        clock_ms=lambda: clock[0],
        **options,
    )
    for n in "ababa":
        h.record(n)
    for g in gaps:
        h.idle()
        clock[0] += g
        h.arrival()
    kw = dict(
        allowed=frozenset("ab"),
        reserve_bytes=5,
        budget_bytes=25,
        inspect=lambda: Snapshot(30, pool),
        load=lambda k: pool.update({k: 10}),
        unload=pool.pop,
    )
    return h, clock, queue, pool, kw


def test_startup_incomplete_gaps_and_exact_margin():
    h, t, _, pool, kw = fixture([120] * 4)
    assert h.preload(**kw).reason == "not_idle"
    h.idle()
    t[0] += 5
    h.idle()
    assert h.timing().elapsed_ms == 5
    assert h.preload(**kw).reason == "insufficient_history"
    t[0] += 115
    h.arrival()
    h.arrival()
    h.idle()
    assert h.timing().comparable == 5 and h.timing().required_ms == 120
    assert h.preload(**kw).ready and "b" in pool
    assert h.preload(**kw).reason == "already_attempted"


def test_elapsed_time_and_conditional_samples():
    h, t, _, pool, kw = fixture([20] * 4 + [180] * 5)
    h.idle()
    assert h.preload(**kw).reason == "short_window"
    t[0] += 25
    assert h.timing().reason == "ready" and h.timing().comparable == 5
    t[0] += 36
    assert h.preload(**kw).reason == "short_window"
    t[0] += 120
    assert h.preload(**kw).reason == "insufficient_history" and pool == {"a": 10}


@pytest.mark.parametrize("reason", ["pending", "short_window", "not_idle"])
def test_last_instant_recheck(reason):
    h, t, q, pool, kw = fixture([120] * 5)
    h.idle()

    def inspect():
        if reason == "pending":
            q[0] = True
        elif reason == "short_window":
            t[0] += 1
        else:
            h.arrival()
        return Snapshot(30, pool)

    kw["inspect"] = inspect
    assert h.preload(**kw).reason == reason and pool == {"a": 10}


def test_actual_load_and_delayed_arrival():
    h, t, _, pool, kw = fixture([250] * 5)
    h.idle()
    started = t[0]

    def slow(k):
        t[0] += 300
        pool[k] = 10

    kw["load"] = slow
    assert h.preload(**kw).ready
    h.arrival(started + 100)
    h.idle()
    assert h.timing().required_ms == 360 and h.timing().comparable == 6
    assert h.timing().reason == "short_window"


def test_delayed_arrival_not_recorded_as_long_idle():
    h, t, _, pool, kw = fixture([250] * 4)
    h.idle()
    start = t[0]
    t[0] += 300
    h.arrival(start + 20)
    h.idle()
    assert h.timing().sufficient == 4
    assert h.preload(**kw).reason == "short_window"


def test_fit_bound_and_rounding():
    h, t, _, pool, kw = fixture([122] * 9 + [121], duration=101)
    h.idle()
    assert h.timing().required_ms == 122 and h.timing().sufficient == 9
    assert h.preload(**kw).ready


def test_bounded_window_forgets_long_gaps():
    h, t, _, pool, kw = fixture([500] * 5 + [10] * 5, window=5)
    h.idle()
    assert h.timing().comparable == 5 and h.timing().sufficient == 0


@pytest.mark.parametrize("reason", ["busy", "insufficient_memory", "withheld", "unknown_duration"])
def test_preserves_existing_controls(reason):
    h, t, _, pool, kw = fixture([500] * 5, duration=0 if reason == "unknown_duration" else 100)
    h.idle()
    if reason == "busy":
        kw["inspect"] = lambda: Snapshot(30, pool, frozenset("a"))
    if reason == "insufficient_memory":
        kw["budget_bytes"] = 10
    if reason == "withheld":
        kw["allowed"] = frozenset()
    assert h.preload(**kw).reason == reason and pool == {"a": 10}


def test_failure_is_never_automatically_retried():
    h, t, _, pool, kw = fixture([500] * 5)
    h.idle()

    def fail(_):
        raise TimeoutError

    kw["load"] = fail
    with pytest.raises(TimeoutError):
        h.preload(**kw)
    assert h.preload(**kw).reason == "already_attempted"


def test_invalid_timestamps():
    h, t, _, _, _ = fixture([10])
    h.idle()
    for at in (True, 9, 11, -1):
        with pytest.raises(InvalidInputError):
            h.arrival(at)
    t[0] = 8
    with pytest.raises(StateMismatchError):
        h.timing()


@pytest.mark.parametrize(
    "options",
    [
        dict(min_gaps=True),
        dict(min_gaps=0),
        dict(min_gaps=65),
        dict(fit_percent=101),
        dict(fit_percent=0),
        dict(margin_percent=-1),
        dict(margin_percent=False),
    ],
)
def test_invalid_config(options):
    with pytest.raises(InvalidInputError):
        fixture(**options)
