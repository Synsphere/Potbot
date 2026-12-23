import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_evidence import Candidate, Evidence, Score, Settings
from potbot.evaluation.routing_portable_receipts import (
    load_portable_quality,
    route_runtime_identity,
)
from potbot.evaluation.routing_resources import Capacity
from tests.unit.test_automatic_routing import ACTOR, Fixture
from tests.unit.test_automatic_routing import rig as rig
from tests.unit.test_portable_qualification import fixture as fixture
from tests.unit.test_portable_qualification import observations, signed

CONTEXT = ACTOR
TARGET = Candidate(
    "ollama", "fixture:latest", "a" * 64, ("evaluation",), 1000000, 1000, True, "profile"
)


def bundle(path, fixture, m=TARGET, *, failures=0):
    source, target, trust, a, b = fixture
    trust = {
        **trust,
        "scope": {**trust["scope"], "workspace_id": str(CONTEXT.workspace_id)},
        "target_runtime_sha256": route_runtime_identity(CONTEXT, m),
    }
    full, pair = observations((source, target, trust, a, b), source_failures=failures)
    now = datetime.now(UTC)
    full = signed(a, {**full["statement"], "completed_at": (now - timedelta(days=2)).isoformat()})
    pair = signed(
        b,
        {
            **pair["statement"],
            "completed_at": (now - timedelta(days=1)).isoformat(),
            "source_observation_sha256": content_hash(full),
        },
    )
    payload = {
        "source": source.to_dict(),
        "target": target.to_dict(),
        "trust": trust,
        "quality": full,
        "equivalence": pair,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return Settings(
        specialized_routing=True, portable_quality_trust={path.name: content_hash(trust)}
    )


def test_exact_granted_runtime_admits_portable_not_native_counts(tmp_path, fixture):
    settings = bundle(tmp_path / "signed.json", fixture)
    accepted, held = load_portable_quality(tmp_path, CONTEXT, [TARGET], settings)
    assert not held
    quality = accepted[TARGET, "evaluation", "simple"]
    result = Score(TARGET, "evaluation", "simple", 99, portable_quality=quality)
    assert result.status == "qualified" and result.uses_portable
    assert (
        result.total == result.passed == 0
        and result.view()["quality_evidence"]["source_total"] == 563
    )
    assert not replace(result, total=1, passed=0).uses_portable
    assert not replace(result, errors=1).uses_portable
    assert not replace(result, maximum_runner_mib=1).uses_portable
    assert quality.current()
    (tmp_path / "signed.json").write_text("{}")
    assert not quality.current()


def test_pins_and_grants_and_scope_prevent_runtime_substitution(tmp_path, fixture):
    settings = bundle(tmp_path / "signed.json", fixture)
    for candidate in (
        replace(TARGET, granted=False),
        replace(TARGET, revision="b" * 64),
        replace(TARGET, profile="new"),
    ):
        accepted, held = load_portable_quality(tmp_path, CONTEXT, [candidate], settings)
        assert not accepted and "portable_target_unavailable" in held.values()
    accepted, held = load_portable_quality(
        tmp_path,
        CONTEXT,
        [TARGET],
        replace(settings, portable_quality_trust={"signed.json": "0" * 64}),
    )
    assert not accepted and "portable_evidence_invalid" in held.values()
    assert not load_portable_quality(
        tmp_path, CONTEXT, [TARGET], replace(settings, measure_runner_memory=True)
    )[0]


def test_opaque_hosted_connection_not_enough_for_weight_equivalence(tmp_path, fixture):
    hosted = replace(TARGET, provider="gemini")
    settings = bundle(tmp_path / "signed.json", fixture, hosted)
    accepted, held = load_portable_quality(tmp_path, CONTEXT, [hosted], settings)
    assert not accepted and "portable_target_identity_unverified" in held.values()


def test_portable_below_threshold_does_not_qualify(tmp_path, fixture):
    settings = bundle(tmp_path / "signed.json", fixture, failures=10)
    accepted, held = load_portable_quality(tmp_path, CONTEXT, [TARGET], settings)
    assert not accepted and "portable_below_target" in held.values()


def test_settings_reject_traversal_and_unpinned_bundle(tmp_path):
    path = tmp_path / "automatic-routing.json"
    for value in ({"../unsafe.json": "a" * 64}, {"safe.json": "not digest"}):
        path.write_text(json.dumps({"portable_quality_trust": value}))
        with pytest.raises(InvalidInputError):
            Settings.read(path)


def test_portable_cell_does_not_reserve_full_benchmark_again(tmp_path, fixture):
    settings = bundle(tmp_path / "signed.json", fixture)
    accepted, _ = load_portable_quality(tmp_path, CONTEXT, [TARGET], settings)
    # Use the existing fixture's scoped database, but the portable receipt is verified
    # against the actual target context first. Ledger observation counts remain native.
    ev = Evidence(Fixture(), ACTOR, "scope", settings)
    scores, attempt = ev.inspect(
        [TARGET], reserve=True, capacity=Capacity(1024**3), portable=accepted
    )
    simple = next(s for s in scores if s.level == "simple")
    assert simple.status == "qualified" and simple.total == 0
    assert attempt is not None and attempt.score.level != "simple"


def test_selector_rechecks_target_capacity_and_bundle_revocation(
    tmp_path, fixture, rig, monkeypatch
):
    import time

    from potbot.api import automatic_routing

    service, start = rig
    router = start()
    path = tmp_path / "signed.json"
    settings = bundle(path, fixture)
    accepted, _ = load_portable_quality(tmp_path, CONTEXT, [TARGET], settings)
    router.settings = settings
    router.scanned = time.monotonic()
    router.scores = [
        Score(
            TARGET,
            "evaluation",
            "simple",
            99,
            cold_bytes=TARGET.size,
            portable_quality=accepted[TARGET, "evaluation", "simple"],
        )
    ]
    monkeypatch.setattr(router, "_current", lambda: True)
    live = []
    monkeypatch.setattr(
        router.discovery, "current", lambda m, **kw: live.append(kw.get("live")) or True
    )
    monkeypatch.setattr(automatic_routing, "benchmark_capacity", lambda *args: Capacity(1024**2))
    assert router.select(CONTEXT, "evaluation", "short") == [TARGET]
    assert live == [True]
    monkeypatch.setattr(automatic_routing, "benchmark_capacity", lambda *args: Capacity(0))
    assert router.select(CONTEXT, "evaluation", "short") == []
    monkeypatch.setattr(automatic_routing, "benchmark_capacity", lambda *args: Capacity(1024**2))
    path.write_text("{}")
    assert router.select(CONTEXT, "evaluation", "short") == []
