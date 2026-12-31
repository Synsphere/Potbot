from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.publisher_resident_guard import (
    COLD_RAM,
    DRIVER_VERSION,
    GIB,
    GPU_UUID_SHA256,
    RESIDENT_RAM,
    HostObservation,
    Listener,
    cold_baseline_record,
    normalize_startup_device_trace,
    observed_device_record,
    require_admission,
    validate_cold_baseline,
)


def cold():
    return HostObservation(
        COLD_RAM,
        11 * GIB,
        GIB,
        0,
        GPU_UUID_SHA256,
        DRIVER_VERSION,
        5100,
        0.0,
        40.0,
        frozenset({11, 22}),
        frozenset(),
        (),
    )


def resident():
    return replace(
        cold(),
        ram_available_bytes=RESIDENT_RAM,
        gpu_free_mib=1500,
        gpu_compute_pids=frozenset({11, 22, 123}),
        model_process_pids=frozenset({123}),
        listeners=(Listener("127.0.0.1", 11457, 123),),
    )


def guard(o):
    require_admission(o, owner_pid=123, baseline_compute_pids=frozenset({11, 22}))


def test_exact_cold_and_resident_floors():
    require_admission(cold())
    guard(resident())


@pytest.mark.parametrize(
    "changes",
    [
        {"ram_available_bytes": COLD_RAM - 1},
        {"gpu_free_mib": 5099},
        {"gpu_temp_c": 78.0},
        {"gpu_util_percent": 85.0},
        {"gpu_util_percent": float("nan")},
        {"c_available_bytes": 10 * GIB},
        {"z_available_bytes": (3 * GIB) // 10},
        {"gpu_index": 1},
        {"gpu_uuid_sha256": "0" * 64},
        {"driver_version": "wrong"},
        {"model_process_pids": frozenset({12})},
        {"listeners": (Listener("127.0.0.1", 11457, 12),)},
    ],
)
def test_cold_rejects(changes):
    with pytest.raises(InvalidInputError):
        require_admission(replace(cold(), **changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"ram_available_bytes": RESIDENT_RAM - 1},
        {"gpu_free_mib": 1499},
        {"gpu_compute_pids": frozenset({11, 22, 123, 456})},
        {"gpu_compute_pids": frozenset({11, 22})},
        {"model_process_pids": frozenset({123, 456})},
        {"model_process_pids": frozenset()},
        {"listeners": (Listener("0.0.0.0", 11457, 123),)},
        {"listeners": (Listener("127.0.0.1", 11457, 456),)},
        {
            "listeners": (
                Listener("127.0.0.1", 11457, 123),
                Listener("127.0.0.1", 11453, 456),
            )
        },
        {"listeners": ()},
    ],
)
def test_resident_rejects(changes):
    with pytest.raises(InvalidInputError):
        guard(replace(resident(), **changes))


def test_wrong_baseline_or_owner():
    with pytest.raises(InvalidInputError):
        require_admission(resident(), owner_pid=123, baseline_compute_pids=frozenset({123, 11, 22}))
    with pytest.raises(InvalidInputError):
        require_admission(resident(), owner_pid=123)


def trace(prefix="0.01.074.176", free=7075):
    return "\n".join(
        [
            f"{prefix} I load_tensors: offloaded 16/33 layers to GPU",
            f"{prefix} I llama_context: n_ctx                 = 4096",
            f"{prefix} I cmn  common_param: system_info: n_threads = 2 (n_threads_batch = 2) / 20 | CUDA : ARCHS = 890 |",
            f"{prefix} I llama_prepare_model_devices: using device CUDA0 (NVIDIA GeForce RTX 4060 Ti) (0000:01:00.0) - {free} MiB free",
        ]
    )


def test_stable_device_hash_only_normalized_observed_facts():
    a = observed_device_record(trace(), resident())
    b = observed_device_record(trace("1.27.258.901", 5555), resident())
    assert a == b
    assert (
        a["observed_offload_trace_sha256"]
        == "51bba04de10817ca04704024ff053e64c767ca21fb6737fd512bd728265e414d"
    )
    assert content_hash(a) == "fe65ca921778ba4c04d0b040d55b69a2b476cedf539ba4a640c2793070590984"


@pytest.mark.parametrize(
    "old,new",
    [
        ("16/33", "15/33"),
        ("4096", "4095"),
        ("threads_batch = 2", "threads_batch = 4"),
        ("CUDA0", "CUDA1"),
        ("offloaded", "did not offload"),
        ("0.01.074.176", "forged"),
    ],
)
def test_startup_blocks_wrong_or_malformed_trace(old, new):
    with pytest.raises(InvalidInputError):
        normalize_startup_device_trace(trace().replace(old, new))


def test_startup_rejects_duplicate_even_identical():
    with pytest.raises(InvalidInputError):
        normalize_startup_device_trace(trace() + "\n" + trace().splitlines()[0])


def baseline_ticks(at):
    elapsed = at - datetime(1601, 1, 1, tzinfo=UTC)
    return (elapsed.days * 86400 + elapsed.seconds) * 10_000_000 + elapsed.microseconds * 10


def test_cold_baseline_strict_precreation_and_fresh():
    stamp = datetime(2026, 12, 28, 22, 0, tzinfo=UTC)
    row = cold_baseline_record(cold(), stamp)
    owner_ticks = baseline_ticks(stamp) + 1
    assert validate_cold_baseline(
        row, content_hash(row), owner_ticks, stamp + timedelta(minutes=1)
    ) == frozenset({11, 22})
    for bad_ticks, now in (
        (owner_ticks - 1, stamp),
        (owner_ticks, stamp + timedelta(minutes=10)),
        (owner_ticks, stamp - timedelta(seconds=1)),
    ):
        with pytest.raises(InvalidInputError):
            validate_cold_baseline(row, content_hash(row), bad_ticks, now)


def test_cold_baseline_rejects_tampering_unsafe_or_unknown():
    stamp = datetime(2026, 12, 28, 22, 0, tzinfo=UTC)
    row = cold_baseline_record(cold(), stamp)
    owner_ticks = baseline_ticks(stamp) + 1
    with pytest.raises(InvalidInputError):
        validate_cold_baseline(row, "0" * 64, owner_ticks, stamp)
    for changes in (
        {"gpu_compute_pids": [11, 11]},
        {"gpu_compute_pids": [22, 11]},
        {"gpu_compute_pids": [True]},
        {"gpu_free_mib": 5099},
        {"ram_available_bytes": COLD_RAM - 1},
        {"model_process_pids": [1]},
        {"listeners": [{}]},
        {"unknown": 1},
        {"observed_at": "2026-12-28T22:00:00Z"},
    ):
        changed = {**row, **changes}
        with pytest.raises(InvalidInputError):
            validate_cold_baseline(changed, content_hash(changed), owner_ticks, stamp)
