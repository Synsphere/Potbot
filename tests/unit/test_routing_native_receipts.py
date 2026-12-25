"""Native admission regrades a pinned full-horizon source, not an offline score."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import routing_native_receipts as native
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.fork_benchmark import SYSTEM
from potbot.evaluation.model_adapter_benchmark import AdapterPlan, run_adapter
from potbot.evaluation.routing_discovery import local_candidates
from potbot.evaluation.routing_evidence import Settings
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.model_io_adapters import adapt_input, contract_from_shape
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner


def test_native_receipt_regrades_and_requires_exact_policy_and_source(tmp_path, monkeypatch):
    actor = WorkspaceContext(uuid4(), uuid4())
    model = "gemma4:test"
    digest = "a" * 64
    runner = LocalOllamaRunner(11455, "gpu")
    profile = LocalGenerationProfile(
        4096, 2, 99, True, 839, 2048, 300, "gemma4-native-chat-v1", 0.9
    )
    rule = RateRule(
        "ollama",
        model,
        0,
        0,
        ("reasoning",),
        ollama_manifest_sha256=digest,
        ollama_runner=runner,
        ollama_generation=profile,
    )
    policy = HostedPolicy(False, (rule,))
    [candidate] = local_candidates(
        [dict(name=model, digest=digest, size=100)], policy, runner=runner
    )
    target = ModelTarget(
        "fixture",
        model,
        "loopback_ollama_v1",
        ("synthesis",),
        "sha256:" + digest,
        base_url=runner.origin + "/api",
        max_output_tokens=2048,
        tier="micro",
    )
    plan = AdapterPlan(
        target,
        "reasoning",
        "complex",
        profile.qualification_adapter,
        split="qualification",
        fixture="routing",
    )
    answers = {}
    for _, q in plan.cases:
        adapted = adapt_input(
            plan.profile, model, SYSTEM, q.prompt, contract_from_shape(q.structured)
        )
        answers[adapted.user] = (
            canonical_json(q.structured) if q.structured is not None else str(q.expected)
        )
    execution = dict(
        options=dict(
            num_ctx=4096, num_thread=2, num_gpu=99, num_predict=2048, temperature=0, seed=839
        ),
        think=True,
        format="text",
        runner="ollama-0.40.17-explicit-cuda0",
        model_manifest=digest,
        minimum_vram_fraction=0.9,
    )
    run = tmp_path / "source"
    result = run_adapter(
        plan,
        run,
        lambda t, p: Generation(
            answers[p.user], 1, 8, 1, returned_model=model, finish_reason="stop"
        ),
        execution_pin=content_hash(execution),
    )
    assert result["meets_adapter_probe_target"]
    manifest = (run / "manifest.json").read_bytes()
    journal = (run / "journal.jsonl").read_bytes()
    evidence = "e" * 64
    entry = dict(
        evidence_sha256=evidence,
        recorded=datetime.now(UTC).date().isoformat(),
        model=model,
        role="reasoning",
        difficulty="complex",
        specialization="reasoning:routing",
        passed=53,
        case_count=53,
        runtime=dict(
            execution_pin=content_hash(execution), target=dict(revision="sha256:" + digest)
        ),
        source_sha256={
            "qualification/manifest.json": hashlib.sha256(manifest).hexdigest(),
            "qualification/journal.jsonl": hashlib.sha256(journal).hexdigest(),
        },
    )
    monkeypatch.setattr(native, "load_catalogue", lambda: [entry])
    bundle = dict(
        schema="potbot-native-adapter-receipt/v1",
        runtime_sha256=route_runtime_identity(actor, candidate),
        recorded=datetime.now(UTC).replace(microsecond=0).isoformat(),
        source_evidence_sha256=evidence,
        manifest_text=manifest.decode(),
        execution_settings_text=canonical_json(execution),
        journal_text=journal.decode(),
    )
    assert native.regrade(bundle, candidate, policy, actor)[:4] == ("reasoning", "complex", 53, 53)
    with pytest.raises(InvalidInputError):
        native.regrade(
            {
                **bundle,
                "journal_text": bundle["journal_text"].replace('"raw": "3"', '"raw": "4"', 1) + " ",
            },
            candidate,
            policy,
            actor,
        )
    with pytest.raises(InvalidInputError):
        native.regrade(bundle, replace(candidate, granted=False), policy, actor)
    with pytest.raises(InvalidInputError):
        native.regrade(
            bundle,
            candidate,
            HostedPolicy(False, (replace(rule, ollama_generation=replace(profile, seed=840)),)),
            actor,
        )
    f = tmp_path / "receipt.json"
    f.write_bytes(canonical_json(bundle).encode())
    pin = hashlib.sha256(f.read_bytes()).hexdigest()
    settings = Settings(specialized_routing=True, native_quality_trust={f.name: pin})
    real = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"version": "0.40.17"})
            )
        ),
    )
    scores, held = native.load_native_quality(tmp_path, actor, [candidate], settings, policy)
    assert not held and len(scores) == 1
    value = scores[(candidate, "reasoning", "complex")]
    assert value.view()["basis"] == "native_regraded" and value.current()
    f.write_text("{}", encoding="utf8")
    assert not value.current()
    scores, held = native.load_native_quality(tmp_path, actor, [candidate], settings, policy)
    assert not scores and held == {"native:receipt.json": "native_evidence_invalid"}
