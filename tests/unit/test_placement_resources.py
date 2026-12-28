"""Physical observer fixture tests, never query the actual GPU."""

import hashlib
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from potbot.evaluation.routing_resources import MIB, ProbeDeferred
from potbot.models import placement_resources as resources
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.placement_coordinator import PlacementSpec

_UUID = "GPU-11111111-2222-3333-4444-555555555555"


@pytest.fixture
def pin(tmp_path):
    binary = tmp_path / "fixture-nvidia.exe"
    binary.write_bytes(b"fixture")
    return resources.NvidiaPin(binary.resolve(), hashlib.sha256(b"fixture").hexdigest(), _UUID)


def test_exact_device_and_current_compute_pids(pin, monkeypatch):
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        resources,
        "_query",
        lambda _pin, field, **kw: {
            "gpu=uuid,memory.total,memory.free": f"{_UUID}, 8192, 6010\n",
            "compute-apps=gpu_uuid,pid": f"{_UUID}, 431\n{_UUID}, 432\n",
        }[field],
    )
    result = resources.observe_nvidia(pin)
    assert (
        result.uuid == _UUID
        and result.free_mib == 6010
        and result.compute_pids == frozenset({431, 432})
    )
    pin.binary.write_bytes(b"changed")
    with pytest.raises(ProbeDeferred, match="binary_mismatch"):
        resources.observe_nvidia(pin)


@pytest.mark.parametrize(
    ("memory", "processes"),
    [
        ("unknown, 8192, 6010", ""),
        (f"{_UUID}, 8192, N/A", ""),
        (f"{_UUID}, 8192, 8193", ""),
        (f"{_UUID}, 8192, 6010", "N/A"),
        (f"{_UUID}, 8192, 6010", "other, 42"),
        (f"{_UUID}, 8192, 6010", f"{_UUID}, 42\n{_UUID}, 42"),
    ],
)
def test_unknown_or_bad_telemetry_held(pin, memory, processes):
    with pytest.raises(ProbeDeferred):
        resources.parse_nvidia(pin, memory, processes, time.monotonic())


def test_physical_observer_requires_independent_allocation_proof(pin, monkeypatch):
    spec = PlacementSpec(
        LocalOllamaRunner(11455, "gpu"),
        "fixture:latest",
        "a" * 64,
        LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9),
        "reasoning",
        "standard",
        12288,
        4800,
    )
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 16000 * MIB)
    proof = resources.AllocationProof(time.monotonic(), True, True, frozenset())
    observer = resources.HostPhysicalObserver(pin, lambda _spec: proof)
    monkeypatch.setattr(
        resources,
        "observe_nvidia",
        lambda _pin: resources.NvidiaObservation(time.monotonic(), _UUID, 8192, 6000, frozenset()),
    )
    result = observer(spec, cold=True)
    assert (
        result.available_ram_mib == 16000
        and result.free_vram_mib == 6000
        and result.all_allocations_accounted
    )
    monkeypatch.setattr(
        resources,
        "observe_nvidia",
        lambda _pin: resources.NvidiaObservation(
            time.monotonic(), _UUID, 8192, 6000, frozenset({123})
        ),
    )
    assert not observer(spec, cold=True).all_allocations_accounted
    proof = replace(proof, permitted_compute_pids=frozenset({123}))
    assert not observer(spec, cold=True).all_allocations_accounted
    assert observer(spec, cold=False).all_allocations_accounted
    proof = replace(proof, gpu_exclusive=False)
    assert not observer(spec, cold=False).all_allocations_accounted
    proof = replace(proof, gpu_exclusive=True, observed=0)
    assert not observer(spec, cold=False).all_allocations_accounted
