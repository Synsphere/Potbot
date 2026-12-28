"""Owner-bound placement state, no real model requests or GPU use."""

import sqlite3
import sys
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.placement_coordinator import (
    PhysicalObservation,
    PlacementCoordinator,
    PlacementSpec,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows cooperative host mutex")


@pytest.fixture
def placement(tmp_path):
    cpu = PlacementSpec(
        LocalOllamaRunner(11456, "cpu"),
        "cpu:latest",
        "b" * 64,
        LocalGenerationProfile(4096, 2, None, False, 7, 128, 60),
        "reasoning",
        "simple",
        4096,
        0,
    )
    gpu = PlacementSpec(
        LocalOllamaRunner(11455, "gpu"),
        "gpu:latest",
        "a" * 64,
        LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9),
        "reasoning",
        "standard",
        12288,
        4800,
    )
    gpu2 = replace(
        gpu, runner=LocalOllamaRunner(11453, "gpu"), model="gpu2:latest", manifest="c" * 64
    )
    by_port = {spec.runner.port: spec for spec in (cpu, gpu, gpu2)}
    owners = {port: "d" * 64 for port in by_port}
    loaded = {}
    requests = []
    authority = Mock()
    authority.permitted.return_value = True
    authority.owner.side_effect = lambda runner: owners[runner.port]
    authority.physical.side_effect = lambda spec, **kw: PhysicalObservation(
        time.monotonic(), 16000, 6000, True, True
    )
    authority.runner_idle.return_value = True
    authority.owner_gone.return_value = False
    transport = Mock()

    def request(runner, owner, method, path, *, data, deadline, maximum):
        assert owner == owners[runner.port]
        assert time.monotonic() < deadline and maximum <= 256 * 1024
        spec = by_port[runner.port]
        requests.append((runner, method, path, data))
        row = {
            "name": spec.model,
            "digest": spec.manifest,
            "size": 1024,
            "size_vram": 1024 if runner.device == "gpu" else 0,
        }
        if method == "GET":
            return {"models": [row] if path == "/api/tags" else loaded.get(runner.port, [])}
        assert data["model"] == spec.model and data["messages"] == []
        assert set(data) <= {"model", "messages", "stream", "keep_alive", "options"}
        if data["keep_alive"] == 0:
            loaded.pop(runner.port, None)
            return {"model": spec.model, "done": True, "done_reason": "unload"}
        assert data["options"]["num_gpu"] == (99 if runner.device == "gpu" else 0)
        assert data["options"]["num_ctx"] == 4096
        loaded[runner.port] = [row]
        return {"model": spec.model, "done": True, "done_reason": "load"}

    transport.request.side_effect = request
    ledger = tmp_path / "placement.sqlite"
    manager = PlacementCoordinator(ledger.resolve(), authority, transport)
    return SimpleNamespace(
        cpu=cpu,
        gpu=gpu,
        gpu2=gpu2,
        manager=manager,
        authority=authority,
        transport=transport,
        loaded=loaded,
        requests=requests,
        by_port=by_port,
        owners=owners,
        ledger=ledger,
        request=request,
    )


def posts(f):
    return [row for row in f.requests if row[1] == "POST"]


def age(f):
    with sqlite3.connect(f.ledger) as db:
        db.execute("UPDATE placement SET idle_since=0")
        db.execute("UPDATE placement_backoff SET retry_after=0")


def test_cpu_gpu_parallel_leases_and_exact_gpu_profile(placement):
    f = placement
    a = f.manager.acquire(f.cpu)
    b = f.manager.acquire(f.gpu)
    f.manager.validate_dispatch(f.cpu, a)
    f.manager.validate_dispatch(f.gpu, b)
    assert len(posts(f)) == 2
    assert posts(f)[0][-1]["options"]["num_gpu"] == 0
    assert posts(f)[1][-1]["options"]["num_gpu"] == 99
    with pytest.raises(ProbeDeferred, match="peer_busy"):
        f.manager.acquire(f.gpu2)
    assert len(posts(f)) == 2
    assert not f.manager.unload_idle(f.gpu)
    f.manager.finish(f.cpu, a, terminal=True)
    f.manager.finish(f.gpu, b, terminal=True)
    age(f)
    assert f.manager.unload_idle(f.gpu)
    assert len(posts(f)) == 3 and posts(f)[-1][-1]["keep_alive"] == 0
    f.manager.acquire(f.gpu2)


def test_untracked_residency_never_adopted_nor_unloaded(placement):
    f = placement
    f.loaded[f.gpu.runner.port] = [
        {"name": f.gpu.model, "digest": f.gpu.manifest, "size": 1024, "size_vram": 1024}
    ]
    with pytest.raises(ProbeDeferred, match="external_residency"):
        f.manager.acquire(f.gpu)
    assert not f.manager.unload_idle(f.gpu)
    assert not posts(f)


def test_authority_denied_or_owner_unknown_no_requests(placement):
    f = placement
    f.authority.permitted.return_value = False
    with pytest.raises(ProbeDeferred, match="qualification_or_policy"):
        f.manager.acquire(f.gpu)
    assert not f.requests
    age(f)
    f.authority.permitted.return_value = True
    f.owners[f.gpu.runner.port] = None
    with pytest.raises(ProbeDeferred, match="owner_unverified"):
        f.manager.acquire(f.gpu)
    assert not f.requests


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"available_ram_mib": 12287}, "ram_or_occupancy"),
        ({"free_vram_mib": 4799}, "vram_or_occupancy"),
        ({"free_vram_mib": None}, "vram_or_occupancy"),
        ({"all_allocations_accounted": False}, "ram_or_occupancy"),
        ({"competing_gpu_load_absent": False}, "vram_or_occupancy"),
        ({"observed": 0}, "ram_or_occupancy"),
    ],
)
def test_resource_preflight_blocks_post_and_backs_off(placement, changes, reason):
    f = placement
    f.authority.physical.side_effect = lambda spec, **kw: replace(
        PhysicalObservation(time.monotonic(), 16000, 6000, True, True), **changes
    )
    with pytest.raises(ProbeDeferred, match=reason):
        f.manager.acquire(f.gpu)
    assert not posts(f)
    with pytest.raises(ProbeDeferred, match="backoff"):
        f.manager.acquire(f.gpu)
    assert not posts(f)


def test_timed_out_load_durably_fenced_across_instances(placement):
    f = placement

    def timeout(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            raise TimeoutError("uncertain delivery")
        return result

    f.transport.request.side_effect = timeout
    with pytest.raises(TimeoutError):
        f.manager.acquire(f.gpu)
    age(f)
    again = PlacementCoordinator(f.ledger.resolve(), f.authority, f.transport)
    with pytest.raises(ProbeDeferred, match="existing_lease_or_uncertain"):
        again.acquire(f.gpu)
    with pytest.raises(ProbeDeferred, match="peer_busy_or_uncertain"):
        again.acquire(f.cpu)
    assert len(posts(f)) == 1
    assert not again.unload_idle(f.gpu)
    f.owners[f.gpu.runner.port] = "e" * 64
    assert not again.reconcile_replaced_owner(f.gpu)
    f.authority.owner_gone.return_value = True
    assert not again.reconcile_replaced_owner(f.gpu)  # Still resident.
    f.loaded.clear()
    assert again.reconcile_replaced_owner(f.gpu)
    f.transport.request.side_effect = f.request
    again.acquire(f.gpu)
    assert len(posts(f)) == 2


def test_token_mismatch_and_unknown_generation_are_never_unloaded(placement):
    f = placement
    a = f.manager.acquire(f.gpu)
    with pytest.raises(ProbeDeferred, match="lease_mismatch"):
        f.manager.validate_dispatch(f.gpu, replace(a, token="wrong"))
    with pytest.raises(ProbeDeferred, match="lease_mismatch"):
        f.manager.finish(f.gpu, replace(a, token="wrong"), terminal=True)
    f.manager.finish(f.gpu, a, terminal=False)
    age(f)
    assert not f.manager.unload_idle(f.gpu)
    assert len(posts(f)) == 1


def test_idle_reuse_requires_current_role_and_no_busy_runner(placement):
    f = placement
    a = f.manager.acquire(f.gpu)
    f.manager.finish(f.gpu, a, terminal=True)
    age(f)
    f.authority.runner_idle.return_value = False
    assert not f.manager.unload_idle(f.gpu)
    with pytest.raises(ProbeDeferred, match="runner_not_idle"):
        f.manager.acquire(f.gpu)
    age(f)
    f.authority.runner_idle.return_value = True
    changed = replace(f.gpu, role="coding")
    f.authority.permitted.return_value = False
    with pytest.raises(ProbeDeferred, match="qualification_or_policy"):
        f.manager.acquire(changed)
    age(f)
    f.authority.permitted.return_value = True
    b = f.manager.acquire(changed)
    assert b.token != a.token and len(posts(f)) == 1


def test_load_wrong_residency_never_returns_lease(placement):
    f = placement

    def mismatched(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            f.loaded[f.gpu.runner.port][0]["size_vram"] = 1
        return result

    f.transport.request.side_effect = mismatched
    with pytest.raises(ProbeDeferred, match="device_mismatch"):
        f.manager.acquire(f.gpu)
    age(f)
    assert not f.manager.unload_idle(f.gpu)
    assert len(posts(f)) == 1


def test_empty_terminal_load_and_unload_verification(placement):
    f = placement
    a = f.manager.acquire(f.gpu)
    f.manager.finish(f.gpu, a, terminal=True)
    age(f)

    def wrong_unload(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            result["done_reason"] = "stop"
        return result

    f.transport.request.side_effect = wrong_unload
    with pytest.raises(ProbeDeferred, match="unload_uncertain"):
        f.manager.unload_idle(f.gpu)
    assert not f.manager.unload_idle(f.gpu)
    assert len(posts(f)) == 2


def test_lease_scope_cannot_change_role_or_level(placement):
    f = placement
    a = f.manager.acquire(f.gpu)
    changed = replace(f.gpu, role="coding", level="complex")
    with pytest.raises(ProbeDeferred, match="lease_mismatch"):
        f.manager.validate_dispatch(changed, a)
    with pytest.raises(ProbeDeferred, match="lease_mismatch"):
        f.manager.finish(changed, a, terminal=True)
    f.manager.validate_dispatch(f.gpu, a)
    f.manager.finish(f.gpu, a, terminal=True)
    b = f.manager.acquire(changed)
    assert b.scope != a.scope and len(posts(f)) == 1


def test_changed_owner_during_load_never_returns_lease(placement):
    f = placement

    def changed(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            f.owners[f.gpu.runner.port] = "e" * 64
        return result

    f.transport.request.side_effect = changed
    with pytest.raises(ProbeDeferred, match="owner_unverified"):
        f.manager.acquire(f.gpu)
    assert len(posts(f)) == 1 and not f.manager.unload_idle(f.gpu)


def test_progress_is_correlated_with_durable_placement_and_never_guesses_percent(placement):
    f = placement
    events = []

    def observer(operation_id, model, device, operation, state, percent):
        with sqlite3.connect(f.ledger) as db:
            row = db.execute(
                "SELECT state FROM placement WHERE port=?", (f.gpu.runner.port,)
            ).fetchone()
        events.append(
            (operation_id, model, device, operation, state, percent, row[0] if row else None)
        )

    f.manager.progress = observer
    lease = f.manager.acquire(f.gpu)
    assert len(events) == 2 and events[0][0] == events[1][0] != lease.token
    assert len(events[0][0]) == 32
    assert events[0][1:] == (f.gpu.model, "gpu", "load", "started", None, "uncertain")
    assert events[1][1:] == (f.gpu.model, "gpu", "load", "completed", None, "active")
    f.manager.finish(f.gpu, lease, terminal=True)
    again = f.manager.acquire(f.gpu)
    assert len(events) == 2  # Warm reuse does not produce another loading bar.
    f.manager.finish(f.gpu, again, terminal=True)
    age(f)
    assert f.manager.unload_idle(f.gpu)
    assert len(events) == 4 and events[2][0] == events[3][0] != events[0][0]
    assert events[2][1:] == (f.gpu.model, "gpu", "unload", "started", None, "uncertain")
    assert events[3][1:] == (f.gpu.model, "gpu", "unload", "completed", None, None)


def test_progress_uncertain_and_notifier_failure_do_not_change_lease(placement):
    f = placement
    observer = Mock(side_effect=RuntimeError("tray unavailable"))
    f.manager.progress = observer
    lease = f.manager.acquire(f.cpu)
    assert observer.call_count == 2
    f.manager.finish(f.cpu, lease, terminal=True)
    observer.side_effect = None
    observer.reset_mock()

    def bad(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            raise TimeoutError("mock interrupted load")
        return result

    f.transport.request.side_effect = bad
    with pytest.raises(TimeoutError):
        f.manager.acquire(f.gpu)
    assert observer.call_count == 2
    first, second = [call.args for call in observer.call_args_list]
    assert (
        first[0] == second[0]
        and first[-2:] == ("started", None)
        and second[-2:] == ("uncertain", None)
    )
    age(f)
    with pytest.raises(ProbeDeferred, match="existing_lease_or_uncertain"):
        f.manager.acquire(f.gpu)
    assert observer.call_count == 2  # No fictitious retry or terminal completion.


def test_unload_failure_emits_uncertain_without_progress_percentage(placement):
    f = placement
    lease = f.manager.acquire(f.cpu)
    f.manager.finish(f.cpu, lease, terminal=True)
    age(f)
    observer = Mock()
    f.manager.progress = observer

    def wrong(*args, **kwargs):
        result = f.request(*args, **kwargs)
        if args[2] == "POST":
            result["done_reason"] = "wrong"
        return result

    f.transport.request.side_effect = wrong
    with pytest.raises(ProbeDeferred, match="unload_uncertain"):
        f.manager.unload_idle(f.cpu)
    start, terminal = [call.args for call in observer.call_args_list]
    assert start[0] == terminal[0] and start[-3:] == ("unload", "started", None)
    assert terminal[-3:] == ("unload", "uncertain", None)
