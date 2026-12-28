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


@pytest.mark.parametrize(
    ("model", "adapter", "think"),
    [("gemma4:test", "gemma4-native-chat-v1", True), ("gpt-oss:20b", "gpt-oss-harmony-v1", "low")],
)
def test_native_receipt_regrades_and_requires_exact_policy_and_source(
    tmp_path, monkeypatch, model, adapter, think
):
    actor = WorkspaceContext(uuid4(), uuid4())
    digest = "a" * 64
    runner = LocalOllamaRunner(11455, "gpu")
    profile = LocalGenerationProfile(4096, 2, 99, think, 839, 2048, 300, adapter, 0.9)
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
        think=think,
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
    if think == "low":
        with pytest.raises(InvalidInputError):
            native.regrade(
                bundle,
                candidate,
                HostedPolicy(
                    False, (replace(rule, ollama_generation=replace(profile, think="medium")),)
                ),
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


def test_reviewed_legacy_mixed_receipt_requires_all_raw_cases_and_exact_live_wire(
    tmp_path, monkeypatch
):
    from dataclasses import asdict

    from potbot.evaluation.routing_probes import probe

    actor = WorkspaceContext(uuid4(), uuid4())
    model, digest = "gemma4:test", "a" * 64
    runner = LocalOllamaRunner(11453, "gpu")
    profile = LocalGenerationProfile(
        4096, 2, 20, True, 839, 2048, 300, "gemma4-native-chat-v1", 0.29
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
    opts = dict(num_gpu=20, num_thread=2, num_ctx=4096, num_predict=2048, temperature=0, seed=839)
    execution = dict(
        model_manifest=digest,
        runner="ollama-0.40.17-explicit-mixed-cuda0",
        options=opts,
        think=True,
        format="native text",
        keep_alive="60s",
        profile=profile.qualification_adapter,
        system=SYSTEM,
        observed_vram_bytes=299,
        observed_model_bytes=1000,
    )
    cases, journal = [], []
    for split, indices in (("screen", range(564, 576)), ("qualification", range(53))):
        for i in indices:
            q = probe("reasoning", "complex", i)
            packet = adapt_input(
                profile.qualification_adapter,
                model,
                SYSTEM,
                q.prompt,
                contract_from_shape(q.structured),
            )
            cid = f"reasoning-complex-{i:04d}"
            cases.append(
                dict(
                    id=cid,
                    index=i,
                    split=split,
                    probe=asdict(q),
                    system=packet.system,
                    user=packet.user,
                )
            )
            body = dict(
                model=model,
                messages=[
                    dict(role="system", content=packet.system),
                    dict(role="user", content=packet.user),
                ],
                stream=False,
                think=True,
                keep_alive="60s",
                options=opts,
            )
            raw = canonical_json(q.structured) if q.structured is not None else str(q.expected)
            # One wrong but valid response; expected Wilson gate is exactly 52/53.
            if split == "qualification" and i == 0:
                raw = str(q.expected + 1)
            ok = q.accepts(raw)
            journal.extend(
                (
                    dict(
                        case=cid, phase="dispatch", request_sha256=content_hash(body), utc=100.0 + i
                    ),
                    dict(
                        case=cid,
                        phase="terminal",
                        split=split,
                        raw=raw,
                        valid=True,
                        passed=ok,
                        strict=ok,
                        finish="stop",
                        elapsed_s=2.0,
                        tokens=3,
                        thinking_chars=0,
                        size=1000,
                        vram=299,
                        utc=102.0 + i,
                    ),
                )
            )
    manifest = dict(
        suite="routing-probes-v1",
        scope="synthetic only",
        model=model,
        artifact=digest,
        profile=profile.qualification_adapter,
        options=opts,
        think=True,
        format="native text",
        cases=cases,
        policy=dict(
            screen_horizon=12,
            screen_minimum=11,
            qualification_horizon=53,
            qualification_minimum=52,
            confidence_target=0.9,
        ),
    )
    bundle = dict(
        schema="potbot-native-legacy-mixed-reasoning/v1",
        runtime_sha256=route_runtime_identity(actor, candidate),
        recorded=datetime.now(UTC).replace(microsecond=0).isoformat(),
        source_evidence_sha256="e" * 64,
        manifest_text=canonical_json(manifest),
        execution_settings_text=canonical_json(execution),
        journal_text="".join(canonical_json(row) + "\n" for row in journal),
    )

    def reviewed(b):
        return dict(
            evidence_sha256=b["source_evidence_sha256"],
            model=model,
            role="reasoning",
            specialization="reasoning:routing",
            difficulty="complex",
            recorded=datetime.now(UTC).date().isoformat(),
            passed=52,
            case_count=53,
            suite_sha256=content_hash(cases),
            runtime=dict(
                execution_pin=content_hash(execution),
                io_profile=profile.qualification_adapter,
                target=dict(
                    revision="sha256:" + digest,
                    base_url=runner.origin + "/api",
                    max_output_tokens=2048,
                ),
            ),
            source_sha256={
                key: hashlib.sha256(b[field].encode()).hexdigest()
                for key, field in (
                    ("manifest.json", "manifest_text"),
                    ("journal.jsonl", "journal_text"),
                    ("execution-settings.json", "execution_settings_text"),
                )
            },
        )

    entry = reviewed(bundle)
    monkeypatch.setattr(native, "load_catalogue", lambda: [entry])
    assert native.regrade(bundle, candidate, policy, actor)[:4] == ("reasoning", "complex", 52, 53)
    assert native.regrade(bundle, candidate, policy, actor)[4] >= 0.9
    # Operator-pinned source bytes are necessary, not sufficient: regrade all
    # cases/receipt identities, reject duplicates and tampered claims.
    for changed in (
        journal[:-1],
        [*journal[:-1], journal[1]],
        [
            {**row, "passed": not row["passed"]} if index == 1 else row
            for index, row in enumerate(journal)
        ],
        [{**row, "vram": 0} if index == 1 else row for index, row in enumerate(journal)],
    ):
        tampered = {
            **bundle,
            "journal_text": "".join(canonical_json(row) + "\n" for row in changed),
        }
        with pytest.raises(InvalidInputError):
            native.regrade(tampered, candidate, policy, actor)
        entry = reviewed(tampered)
        with pytest.raises(InvalidInputError):
            native.regrade(tampered, candidate, policy, actor)
        entry = reviewed(bundle)
    with pytest.raises(InvalidInputError):
        native.regrade(
            bundle,
            candidate,
            HostedPolicy(
                False,
                (replace(rule, ollama_generation=replace(profile, minimum_vram_fraction=0.28)),),
            ),
            actor,
        )
    with pytest.raises(InvalidInputError):
        native.regrade(bundle, replace(candidate, granted=False), policy, actor)
    # Admission keeps the existing pinned receipt, current runner version and resource checks.
    path = tmp_path / "legacy.json"
    path.write_bytes(canonical_json(bundle).encode())
    settings = Settings(
        specialized_routing=True,
        native_quality_trust={path.name: hashlib.sha256(path.read_bytes()).hexdigest()},
    )
    monkeypatch.setattr(native, "_runner_version", lambda _origin: "0.40.17")
    scores, held = native.load_native_quality(tmp_path, actor, [candidate], settings, policy)
    assert not held and scores[(candidate, "reasoning", "complex")].source_passed == 52
    monkeypatch.setattr(native, "_runner_version", lambda _origin: "0.40.18")
    scores, held = native.load_native_quality(tmp_path, actor, [candidate], settings, policy)
    assert not scores and held == {"native:legacy.json": "native_runner_version_changed"}

    # Verified owner observation overrides the bare endpoint probe, and is
    # retained in the receipt current check.
    observed = ["0.40.17"]
    scores, held = native.load_native_quality(
        tmp_path, actor, [candidate], settings, policy, version_observer=lambda origin: observed[0]
    )
    assert not held and scores[(candidate, "reasoning", "complex")].current()
    observed[0] = "0.40.18"
    assert not scores[(candidate, "reasoning", "complex")].current()
