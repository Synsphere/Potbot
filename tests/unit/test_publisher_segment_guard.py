from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import publisher_resident_guard as g


def cold():
    return g.HostObservation(
        0,
        11 * g.GIB,
        g.GIB,
        0,
        g.GPU_UUID_SHA256,
        g.DRIVER_VERSION,
        0,
        1,
        40,
        frozenset({11}),
        frozenset(),
        (),
    )


def resident():
    return replace(
        cold(),
        gpu_compute_pids=frozenset({11, 123}),
        model_process_pids=frozenset({123}),
        listeners=(g.Listener("127.0.0.1", 11457, 123),),
    )


def test_policy_waives_only_conservative_floors():
    g.require_admission(cold(), resource_policy=g.SEGMENT_RESOURCE_POLICY)
    g.require_admission(
        resident(),
        owner_pid=123,
        baseline_compute_pids=frozenset({11}),
        resource_policy=g.SEGMENT_RESOURCE_POLICY,
    )
    with pytest.raises(InvalidInputError):
        g.require_admission(cold())
    with pytest.raises(InvalidInputError):
        g.require_admission(cold(), cold_gpu_floor_mib=4500)
    with pytest.raises(InvalidInputError):
        g.require_admission(
            cold(), cold_gpu_floor_mib=4500, resource_policy=g.SEGMENT_RESOURCE_POLICY
        )
    with pytest.raises(InvalidInputError):
        g.require_admission(cold(), resource_policy="other")


@pytest.mark.parametrize(
    "changes",
    [
        {"ram_available_bytes": -1},
        {"gpu_free_mib": -1},
        {"ram_available_bytes": True},
        {"gpu_free_mib": True},
        {"gpu_temp_c": 78},
        {"gpu_util_percent": 85},
        {"gpu_temp_c": float("nan")},
        {"gpu_util_percent": -1},
        {"c_available_bytes": 10 * g.GIB},
        {"z_available_bytes": 3 * g.GIB // 10},
        {"gpu_uuid_sha256": "0" * 64},
        {"gpu_index": 1},
        {"driver_version": "wrong"},
        {"model_process_pids": frozenset({2})},
        {"listeners": (g.Listener("127.0.0.1", 11457, 2),)},
    ],
)
def test_segment_preserves_hard_cold_fences(changes):
    with pytest.raises(InvalidInputError):
        g.require_admission(replace(cold(), **changes), resource_policy=g.SEGMENT_RESOURCE_POLICY)


@pytest.mark.parametrize(
    "changes",
    [
        {"gpu_compute_pids": frozenset({11, 123, 456})},
        {"gpu_compute_pids": frozenset({11})},
        {"model_process_pids": frozenset({123, 456})},
        {"listeners": (g.Listener("0.0.0.0", 11457, 123),)},
        {"listeners": ()},
        {"gpu_temp_c": 78},
        {"c_available_bytes": 10 * g.GIB},
    ],
)
def test_segment_preserves_hard_resident_fences(changes):
    with pytest.raises(InvalidInputError):
        g.require_admission(
            replace(resident(), **changes),
            owner_pid=123,
            baseline_compute_pids=frozenset({11}),
            resource_policy=g.SEGMENT_RESOURCE_POLICY,
        )


def test_baseline_binds_exact_segment_manifest_and_policy():
    now = datetime.now(UTC)
    stamp = now - timedelta(seconds=2)
    born = now - timedelta(seconds=1)
    ticks = 116444736000000000 + int(born.timestamp()) * 10000000 + born.microsecond * 10
    row = g.cold_baseline_record(
        cold(),
        stamp,
        resource_policy=g.SEGMENT_RESOURCE_POLICY,
        manifest_sha256="a" * 64,
    )
    assert row["schema"] == g.SEGMENT_COLD_BASELINE
    assert g.validate_cold_baseline(
        row,
        content_hash(row),
        ticks,
        now,
        resource_policy=g.SEGMENT_RESOURCE_POLICY,
        manifest_sha256="a" * 64,
    ) == frozenset({11})
    for kwargs in (
        {},
        {"resource_policy": g.SEGMENT_RESOURCE_POLICY, "manifest_sha256": "b" * 64},
        {"resource_policy": g.SEGMENT_RESOURCE_POLICY},
    ):
        with pytest.raises(InvalidInputError):
            g.validate_cold_baseline(row, content_hash(row), ticks, now, **kwargs)
    with pytest.raises(InvalidInputError):
        g.cold_baseline_record(cold(), stamp, resource_policy=g.SEGMENT_RESOURCE_POLICY)


def test_observer_captures_actual_sample_before_rejection(monkeypatch):
    sample = replace(cold(), gpu_temp_c=80)
    monkeypatch.setattr(g, "observe_host", lambda: sample)
    seen = []
    with pytest.raises(InvalidInputError):
        g.cold_admission(resource_policy=g.SEGMENT_RESOURCE_POLICY, observer=seen.append)
    assert seen == [sample]
    owner = g.Owner(123, 1, Path("not-used"), "a" * 64)
    monkeypatch.setattr(g.Owner, "verify", lambda self: None)
    with pytest.raises(InvalidInputError):
        g.resident_admission(
            owner,
            frozenset({11}),
            resource_policy=g.SEGMENT_RESOURCE_POLICY,
            observer=seen.append,
        )
    assert seen == [sample, sample]
