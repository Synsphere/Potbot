from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation import publisher_resident_guard as g
from potbot.models import native_desktop_guard as d

FRONT = g.Listener("127.0.0.1", 3100, 11)
OWN = g.Listener("127.0.0.1", 11457, 123)


def cold():
    return g.HostObservation(
        g.COLD_RAM,
        11 * g.GIB,
        g.GIB,
        0,
        g.GPU_UUID_SHA256,
        g.DRIVER_VERSION,
        5100,
        0.0,
        40.0,
        frozenset({11, 22}),
        frozenset(),
        (FRONT,),
    )


def resident():
    return replace(
        cold(),
        ram_available_bytes=g.RESIDENT_RAM,
        gpu_free_mib=1500,
        model_process_pids=frozenset({123}),
        gpu_compute_pids=frozenset({11, 22, 123}),
        listeners=(FRONT, OWN),
    )


def resolver(listener):
    return listener == FRONT


def test_verified_frontend_only_cold_preserves_actual_sample(monkeypatch):
    actual = cold()
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    assert d.cold_admission(frontend_resolver=resolver) is actual
    assert actual.listeners == (FRONT,) and actual.gpu_compute_pids == frozenset({11, 22})
    with pytest.raises(InvalidInputError):
        g.require_admission(actual)


def test_verified_frontend_only_resident_rechecks_owner_twice(monkeypatch):
    actual = resident()
    calls = []
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    owner = g.Owner(123, 1, Path("unused"), "a" * 64)
    monkeypatch.setattr(g.Owner, "verify", lambda self: calls.append(self.pid))
    assert d.resident_admission(owner, frozenset({11, 22}), frontend_resolver=resolver) is actual
    assert calls == [123, 123] and actual.listeners == (FRONT, OWN)


@pytest.mark.parametrize(
    "changes",
    [
        {"listeners": (g.Listener("0.0.0.0", 3100, 11),)},
        {"listeners": (g.Listener("::1", 3100, 11),)},
        {"listeners": (g.Listener("127.0.0.1", 3100, None),)},
        {"listeners": (g.Listener("127.0.0.1", 3100, 22),)},
        {"listeners": (FRONT, FRONT)},
        {"listeners": (FRONT, g.Listener("0.0.0.0", 3100, 22))},
        {"listeners": (FRONT, g.Listener("127.0.0.1", 11453, 22))},
        {"model_process_pids": frozenset({11})},
        {"model_process_pids": frozenset({22})},
        {"ram_available_bytes": g.COLD_RAM - 1},
        {"gpu_free_mib": 5099},
        {"gpu_temp_c": 78.0},
        {"gpu_util_percent": 85.0},
        {"c_available_bytes": 10 * g.GIB},
    ],
)
def test_frontend_cannot_weaken_other_cold_checks(monkeypatch, changes):
    actual = replace(cold(), **changes)
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    with pytest.raises(InvalidInputError):
        d.cold_admission(frontend_resolver=resolver)


@pytest.mark.parametrize(
    "changes",
    [
        {"gpu_compute_pids": frozenset({11, 22, 123, 456})},
        {"model_process_pids": frozenset({123, 456})},
        {"listeners": (FRONT, OWN, g.Listener("127.0.0.1", 11455, 456))},
        {"listeners": (FRONT, g.Listener("127.0.0.1", 11457, 456))},
        {"listeners": (FRONT, OWN, g.Listener("0.0.0.0", 3100, 11))},
        {"ram_available_bytes": g.RESIDENT_RAM - 1},
        {"gpu_free_mib": 1499},
    ],
)
def test_frontend_cannot_weaken_other_resident_checks(monkeypatch, changes):
    actual = replace(resident(), **changes)
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    owner = g.Owner(123, 1, Path("unused"), "a" * 64)
    monkeypatch.setattr(g.Owner, "verify", lambda self: None)
    with pytest.raises(InvalidInputError):
        d.resident_admission(owner, frozenset({11, 22}), frontend_resolver=resolver)


def test_no_resolver_preserves_original_standalone_guard(monkeypatch):
    calls = []

    def fail():
        calls.append(True)
        raise InvalidInputError("unchanged")

    monkeypatch.setattr(g, "cold_admission", fail)
    with pytest.raises(InvalidInputError):
        d.cold_admission()
    assert calls == [True]


def test_resolver_denial_and_non_bool_fail(monkeypatch):
    monkeypatch.setattr(g, "observe_host", cold)
    for value in (False, None, 1):
        with pytest.raises(InvalidInputError):
            d.cold_admission(frontend_resolver=lambda _, v=value: v)
