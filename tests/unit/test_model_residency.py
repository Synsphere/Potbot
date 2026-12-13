from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.model_residency import Footprint, Snapshot, ensure_resident


@pytest.fixture
def pool():
    sizes = {"a": Footprint(40, 50, 1), "b": Footprint(20, 10, 5), "c": Footprint(30, 30, 1)}
    state = {"a": 40, "b": 20}
    return dict(
        profiles=sizes,
        reserve_bytes=10,
        budget_bytes=80,
        inspect=lambda: Snapshot(120 - sum(state.values()), state),
        load=lambda k: state.update({k: sizes[k].ram_bytes}),
        unload=state.pop,
    )


def test_demand_and_cost_per_byte(pool):
    outcome = ensure_resident("c", **pool)
    assert outcome.ready and outcome.evicted == ("a",) and outcome.loads == 1
    assert outcome.remaining_bytes == 70
    assert ensure_resident("c", **pool).loads == 0


def test_forecast_changes_victim(pool):
    pool["profiles"]["b"] = Footprint(20, 10, 1)
    assert ensure_resident("c", **pool).evicted == ("b",)


def test_multiple_evictions(pool):
    pool["budget_bytes"] = 40
    assert ensure_resident("c", **pool).evicted == ("a", "b")


def test_busy_workers_protected(pool):
    read = pool["inspect"]
    pool["inspect"] = lambda: replace(read(), busy=frozenset({"a"}))
    assert ensure_resident("a", **pool).reason == "busy"
    assert ensure_resident("c", **pool).evicted == ("b",)
    pool["budget_bytes"] = 25
    assert not ensure_resident("b", **pool).ready
    assert set(read().loaded) == {"a", "c"}


def test_no_eligible_worker_never_mutates(pool):
    pool["budget_bytes"] = 1
    assert ensure_resident(None, **pool).reason == "withheld"
    assert set(pool["inspect"]().loaded) == {"a", "b"}


def test_impossible_budget_preserves_residents(pool):
    pool["budget_bytes"] = 29
    r = ensure_resident("c", **pool)
    assert not r.ready and not r.evicted and r.loads == 0


def test_host_pressure_independent_of_model_budget(pool):
    pool.update(reserve_bytes=75, budget_bytes=200)
    assert ensure_resident("c", **pool).evicted == ("a", "b")


def test_rereads_before_load_when_free_ram_does_not_recover(pool):
    read = pool["inspect"]
    pool["inspect"] = lambda: replace(read(), available_bytes=5)
    r = ensure_resident("c", **pool)
    assert not r.ready and r.evicted == ("a",) and r.loads == 0


def test_larger_than_predicted_worker_is_unloaded(pool):
    pool["load"] = lambda k: pool["inspect"]().loaded.update({k: 100})
    result = ensure_resident("c", **pool)
    assert not result.ready and result.evicted == ("a", "c")
    assert set(pool["inspect"]().loaded) == {"b"}


@pytest.mark.parametrize(
    "bad",
    [
        "budget",
        "negative",
        "missing",
        "boolean",
        "profile",
        "foreign",
        "busy",
        "zero",
        "noop",
        "load",
    ],
)
def test_invalid_or_unconfirmed_state(pool, bad):
    if bad == "budget":
        pool["budget_bytes"] = 0
    elif bad == "negative":
        pool["reserve_bytes"] = -1
    elif bad == "missing":
        del pool["profiles"]["c"]
    elif bad == "boolean":
        pool["reserve_bytes"] = True
    elif bad == "profile":
        pool["profiles"]["b"] = Footprint(20, 10, -1)
    elif bad == "foreign":
        pool["inspect"] = lambda: Snapshot(10, {"foreign": 1})
    elif bad == "busy":
        pool["inspect"] = lambda: Snapshot(10, {}, frozenset({"a"}))
    elif bad == "zero":
        pool["inspect"] = lambda: Snapshot(10, {"a": 0})
    elif bad == "noop":
        pool["unload"] = lambda k: None
    elif bad == "load":
        pool["load"] = lambda k: None
    with pytest.raises((InvalidInputError, StateMismatchError)):
        ensure_resident("c", **pool)
