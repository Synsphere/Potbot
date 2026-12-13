import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.model_demand import DemandHistory
from potbot.evaluation.model_residency import Footprint, Snapshot

PROFILES = {k: Footprint(10, 10, 99) for k in "abc"}


def history(seq="", **kwargs):
    h = DemandHistory(PROFILES, **kwargs)
    for key in seq:
        h.record(key)
    return h


def hooks(pool):
    return dict(
        reserve_bytes=5,
        budget_bytes=20,
        inspect=lambda: Snapshot(50 - sum(pool.values()), pool),
        load=lambda k: pool.update({k: 10}),
        unload=pool.pop,
    )


def test_online_only_and_cold_start():
    h = history()
    assert h.forecast().weights == dict.fromkeys("abc", 1)
    for k in "abab":
        assert h.forecast().next_worker is None
        h.record(k)
    h.record("a")
    f = h.forecast()
    assert (f.next_worker, f.matches, f.transitions) == ("b", 2, 2)
    assert f.weights == dict(a=4, b=3, c=1)
    f.weights["a"] = 0
    assert h.forecast().weights["a"] == 4


def test_history_forgets_old_transition():
    h = history("ababacaca", window=5)
    assert h.forecast().next_worker == "c"
    assert h.forecast().weights == dict(a=4, b=1, c=3)


def test_frequency_cutoff_is_inclusive():
    assert history("ababababaca").forecast().next_worker == "b"
    assert history("ababababaca", minimum_percent=81).forecast().next_worker is None
    assert history("abaca").forecast().next_worker is None


def test_forecast_alters_retention_without_changing_route():
    pool = {"a": 10, "b": 10}
    h = history("aaaa")
    r = h.admit("c", **hooks(pool))
    assert r.ready and r.evicted == ("b",) and pool == {"a": 10, "c": 10}
    assert h.forecast().weights["c"] == 2


def test_preload_is_not_an_observation():
    pool = {"a": 10}
    h = history("ababa")
    f = h.forecast()
    assert h.preload(frozenset("b"), **hooks(pool)).loads == 1
    assert h.preload(frozenset("b"), **hooks(pool)).reason == "already_resident"
    assert h.forecast() == f
    assert h.admit("b", **hooks(pool)).loads == 0
    assert h.forecast().weights["b"] == 4


@pytest.mark.parametrize(
    "case", ["permission", "budget", "reserve", "busy", "unknown", "cold", "overshoot"]
)
def test_no_speculative_evictions(case):
    pool = {"a": 10}
    h = history("" if case == "cold" else "ababa")
    f = h.forecast()
    kw = hooks(pool)
    allowed = frozenset("b")
    if case == "budget":
        kw["budget_bytes"] = 15
    if case == "reserve":
        kw["reserve_bytes"] = 35
    if case == "busy":
        kw["inspect"] = lambda: Snapshot(40, pool, frozenset("a"))
    if case == "permission":
        allowed = frozenset("a")
    if case == "overshoot":
        kw["load"] = lambda k: pool.update({k: 18})
    if case == "unknown":
        with pytest.raises(InvalidInputError):
            h.preload(frozenset("x"), **kw)
    else:
        assert not h.preload(allowed, **kw).ready
    assert pool == {"a": 10} and h.forecast() == f


def test_denied_or_failed_requests_are_not_recorded():
    h = history()
    kw = hooks({})
    assert not h.admit(None, **kw).ready
    assert not h.admit("b", **{**kw, "budget_bytes": 1}).ready
    with pytest.raises(StateMismatchError):
        h.admit("b", **{**kw, "load": lambda k: None})
    with pytest.raises(InvalidInputError):
        h.record("x")
    assert h.forecast() == history().forecast()


@pytest.mark.parametrize(
    "options",
    [
        dict(window=True),
        dict(window=2),
        dict(window=10001),
        dict(min_transitions=1),
        dict(min_transitions=64),
        dict(minimum_percent=50),
        dict(minimum_percent=101),
    ],
)
def test_invalid_limits(options):
    with pytest.raises(InvalidInputError):
        history(**options)
