"""Exact floor/policy/owner/receipt authority; only fixture metadata reads."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.domain.serialization import content_hash
from potbot.models import placement_authority as authority
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, OwnerPin


@pytest.fixture
def managed(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    runner = LocalOllamaRunner(11455, "gpu")
    generation = LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9)
    name, digest = "fixture:latest", "a" * 64
    rule = RateRule(
        "ollama", name, 0, 0, ("reasoning",), None, digest, runner, ollama_generation=generation
    )
    policy = HostedPolicy(rules=(rule,))
    provider = root / "providers.json"
    provider.write_text(json.dumps(policy.to_dict()), encoding="utf-8")
    settings = root / "routing.json"
    settings.write_text(
        json.dumps(
            {"specialized_routing": True, "native_quality_trust": {"fixture.json": "f" * 64}}
        ),
        encoding="utf-8",
    )
    floors = root / "floors.json"
    floor = {
        "runner": runner.to_dict(),
        "model": name,
        "manifest_sha256": digest,
        "generation_sha256": content_hash(generation.to_dict()),
        "ram_floor_mib": 12288,
        "vram_floor_mib": 4800,
    }
    floors.write_text(json.dumps({"schema_version": 1, "entries": [floor]}), encoding="utf-8")
    binary = root / "fixture.exe"
    binary.write_bytes(b"fixture")
    models = (ModelPin(name, digest, generation),)
    pin = OwnerPin(
        runner, 1, 1, binary, authority.ollama_service.BINARY_SHA256, "b" * 64, "c" * 64, models
    )
    resolver = Mock(return_value=pin)
    transport = Mock()

    def query(_runner, owner, method, path, **kw):
        assert owner == pin.identity and method == "GET" and kw["data"] is None
        if path == "/api/version":
            return {"version": "0.40.17"}
        return {"models": [{"name": name, "digest": digest, "size": 1234}]}

    transport.request.side_effect = query
    monkeypatch.setattr(
        authority,
        "verified_runner",
        Mock(return_value=SimpleNamespace(runner=runner, binary=binary)),
    )
    monkeypatch.setattr(
        authority, "_publication_inputs", Mock(return_value=(pin.store_profile_sha256, models))
    )

    def load(_root, _context, candidates, _settings, _policy, *, version_observer):
        assert version_observer(runner.origin) == "0.40.17"
        return {
            (candidates[0], "reasoning", "standard"): Mock(
                current=lambda: version_observer(runner.origin) == "0.40.17"
            )
        }, {}

    loader = Mock(side_effect=load)
    monkeypatch.setattr(authority, "load_native_quality", loader)
    observer, idle, gone = Mock(), Mock(return_value=False), Mock(return_value=False)
    auth = authority.ManagedAuthority(
        root, provider, settings, floors, object(), resolver, transport, observer, idle, gone
    )
    spec = auth.spec_for(name, "reasoning", "standard")
    assert spec is not None
    return SimpleNamespace(
        auth=auth,
        spec=spec,
        floor=floor,
        floors=floors,
        settings=settings,
        provider=provider,
        resolver=resolver,
        pin=pin,
        transport=transport,
        loader=loader,
        idle=idle,
        gone=gone,
    )


def test_exact_role_level_and_floor_native_receipt(managed):
    f = managed
    assert f.auth.permitted(f.spec)
    assert [call.args[3] for call in f.transport.request.call_args_list] == [
        "/api/tags",
        "/api/version",
        "/api/version",
    ]
    assert not f.auth.permitted(replace(f.spec, level="complex"))
    assert not f.auth.permitted(replace(f.spec, role="coding"))
    assert not f.auth.permitted(replace(f.spec, ram_floor_mib=4096))
    assert not f.auth.permitted(replace(f.spec, vram_floor_mib=1024))
    assert not f.auth.runner_idle(f.spec.runner, f.pin.identity)
    assert not f.auth.owner_gone(f.spec.runner, f.pin.identity)


def test_wrong_owner_and_untrusted_receipt_never_eligible(managed):
    f = managed
    f.resolver.return_value = replace(f.pin, store_profile_sha256="d" * 64)
    assert not f.auth.permitted(f.spec)
    f.transport.request.assert_not_called()
    f.resolver.return_value = f.pin
    f.loader.side_effect = None
    f.loader.return_value = ({}, {})
    assert not f.auth.permitted(f.spec)
    f.settings.write_text(json.dumps({"specialized_routing": True}), encoding="utf-8")
    f.transport.request.reset_mock()
    assert not f.auth.permitted(f.spec)
    f.transport.request.assert_not_called()


def test_floor_duplicates_and_generation_mismatch_held(managed):
    f = managed
    f.floors.write_text(
        json.dumps({"schema_version": 1, "entries": [f.floor, f.floor]}), encoding="utf-8"
    )
    assert not f.auth.permitted(f.spec)
    assert f.auth.spec_for(f.spec.model, "reasoning", "standard") is None
    f.floors.write_text(
        json.dumps({"schema_version": 1, "entries": [{**f.floor, "generation_sha256": "e" * 64}]}),
        encoding="utf-8",
    )
    assert not f.auth.permitted(f.spec)
    assert f.auth.spec_for(f.spec.model, "reasoning", "standard") is None
