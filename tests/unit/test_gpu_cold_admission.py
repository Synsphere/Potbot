"""Read-only cold evidence stays separate from physical placement and routing."""

import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.evaluation import gpu_cold_admission as cold
from potbot.evaluation.routing_evidence import Settings
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    runner = LocalOllamaRunner(11455, "gpu")
    profile = LocalGenerationProfile(4096, 4, 99, False, 19, 128, 300, minimum_vram_fraction=0.9)
    digest = "a" * 64
    model = "test:latest"
    rule = RateRule(
        "ollama",
        model,
        0,
        0,
        ("reasoning",),
        None,
        digest,
        runner,
        ollama_generation=profile,
    )
    policy = HostedPolicy(rules=(rule,))
    path = tmp_path / "providers.json"
    path.write_text(json.dumps(policy.to_dict()), encoding="utf-8")
    inventory = Mock(
        side_effect=lambda **kw: (
            [] if kw.get("resident") else [{"name": model, "digest": digest, "size": 1000000}]
        )
    )
    verify = Mock(return_value=SimpleNamespace(runner=runner))
    quality = Mock(current=Mock(return_value=True), expires_at=time.time() + 600)

    def load(_root, _context, candidates, _settings, _policy):
        return {(candidates[0], "reasoning", "simple"): quality}, {}

    loader = Mock(side_effect=load)
    monkeypatch.setattr(cold, "verified_runner", verify)
    monkeypatch.setattr(cold, "local_inventory", inventory)
    monkeypatch.setattr(cold, "load_native_quality", loader)
    settings = Settings(specialized_routing=True)
    owned = Mock(return_value=True)
    args = (tmp_path, path, policy, settings, object(), model, "reasoning", "simple", owned)
    return SimpleNamespace(
        args=args,
        policy=policy,
        path=path,
        runner=runner,
        model=model,
        digest=digest,
        profile=profile,
        verify=verify,
        inventory=inventory,
        quality=quality,
        loader=loader,
        owned=owned,
    )


def test_cold_receipt_is_not_loaded_or_live(fixture):
    evidence = cold.inspect_cold_native(*fixture.args)
    assert evidence is not None and evidence.role == "reasoning" and evidence.level == "simple"
    assert evidence.model.revision == fixture.digest and evidence.quality is fixture.quality
    assert fixture.inventory.call_count == 2
    assert fixture.owned.call_count == 2
    assert fixture.verify.call_count == fixture.loader.call_count == 1


def test_no_unowned_endpoint_or_wrong_managed_store(fixture):
    fixture.owned.return_value = False
    assert cold.inspect_cold_native(*fixture.args) is None
    fixture.inventory.assert_not_called()
    fixture.owned.return_value = True
    fixture.verify.side_effect = ValueError("wrong store")
    with pytest.raises(ValueError, match="wrong store"):
        cold.inspect_cold_native(*fixture.args)
    fixture.inventory.assert_not_called()


def test_wrong_digest_and_occupied_runner_never_load_receipt(fixture):
    fixture.inventory.side_effect = None
    fixture.inventory.return_value = [{"name": fixture.model, "digest": "b" * 64, "size": 1000000}]
    assert cold.inspect_cold_native(*fixture.args) is None
    fixture.inventory.return_value = [
        {"name": fixture.model, "digest": fixture.digest, "size": 1000000}
    ]
    assert cold.inspect_cold_native(*fixture.args) is None
    fixture.loader.assert_not_called()


def test_exact_role_and_difficulty(fixture):
    args = list(fixture.args)
    args[-2] = "complex"
    assert cold.inspect_cold_native(*args) is None
    args[-3] = "coding"
    with pytest.raises(ScopeDeniedError):
        cold.inspect_cold_native(*args)


def test_expired_receipt_and_policy_changed(fixture):
    fixture.quality.current.return_value = False
    assert cold.inspect_cold_native(*fixture.args) is None
    fixture.quality.current.return_value = True
    fixture.path.write_text(json.dumps(HostedPolicy().to_dict()), encoding="utf-8")
    assert cold.inspect_cold_native(*fixture.args) is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({}, None),
        ({"available_ram_mib": 12287}, "gpu_cold_ram_floor"),
        ({"available_ram_mib": None}, "gpu_cold_ram_floor"),
        ({"free_vram_mib": 4799}, "gpu_cold_vram_floor"),
        ({"free_vram_mib": None}, "gpu_cold_vram_floor"),
        ({"exclusive_reservation": False}, "gpu_reservation_required"),
        ({"listener_owned": False}, "gpu_listener_unverified"),
        ({"all_gpu_runners_empty": False}, "gpu_occupancy_unknown_or_busy"),
        ({"competing_gpu_load_absent": False}, "gpu_occupancy_unknown_or_busy"),
        ({"observed_monotonic": 0}, "gpu_physical_snapshot_stale"),
    ],
)
def test_cold_floor_and_ownership(fixture, changes, reason):
    evidence = cold.inspect_cold_native(*fixture.args)
    assert evidence is not None
    floors = cold.ColdFloors(
        fixture.model, fixture.digest, content_hash(fixture.profile.to_dict()), 12288, 4800
    )
    snapshot = cold.ColdPhysicalSnapshot(time.monotonic(), 12288, 4800, True, True, True, True)
    assert cold.cold_hold(evidence, floors, fixture.policy, replace(snapshot, **changes)) == reason
    assert (
        cold.cold_hold(evidence, replace(floors, generation_sha256="bad"), fixture.policy, snapshot)
        == "gpu_cold_floors_unpinned"
    )
