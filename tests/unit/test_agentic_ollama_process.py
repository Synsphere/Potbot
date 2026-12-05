"""Process attribution, frozen measurement coverage and independent reviewer aliases."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import agentic_ollama_process as process
from potbot.evaluation import agentic_ollama_transport as transport
from potbot.evaluation.agentic_experiments import audit_atomic_experiment, freeze_atomic_experiment
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    observe_case,
    prompt_for_case,
    summarise,
)
from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment
from potbot.evaluation.agentic_ollama_process import (
    PROCESS_PROFILE_KEY,
    OllamaProcessMemory,
    ProcessSnapshot,
    process_memory_profile,
)
from potbot.evaluation.agentic_reviewers import (
    build_reviewer_bundle,
    calibrate_reviewers,
    reviewer_suite,
)

BASE = "http://127.0.0.1:11438/api"
METHOD = "windows-peak-working-set/v1"


def model(name: str, digit: str, role: str = "evidence") -> ModelTarget:
    return ModelTarget(
        name, name, "loopback_ollama_v1", (role,), f"sha256:{digit * 64}", base_url=BASE
    )


def case() -> RoleCase:
    return RoleCase(
        "literal",
        "evidence",
        "Return ok",
        "exact_text",
        "ok",
        context={"atomic_kind": "parse_json"},
    )


def memory(layer: str = "c") -> OllamaProcessMemory:
    return OllamaProcessMemory(METHOD, "1" * 64, "2" * 64, layer * 64, 9 * 1024**2)


@pytest.mark.parametrize("fault", [None, "restarted", "another-model", "changed-manifest", "size"])
def test_memory_attaches_only_to_the_stable_runner_and_exact_manifest(tmp_path, monkeypatch, fault):
    blobs = tmp_path / "blobs"
    blobs.mkdir()
    weights = blobs / ("sha256-" + "c" * 64)
    weights.write_bytes(b"fixture gguf")
    manifest = json.dumps(
        {
            "layers": [
                {
                    "mediaType": "application/vnd.ollama.image.model",
                    "digest": "sha256:" + ("d" if fault == "another-model" else "c") * 64,
                    "size": weights.stat().st_size + (fault == "size"),
                }
            ]
        }
    ).encode()
    digest = sha256(manifest).hexdigest()
    (blobs / ("sha256-" + digest)).write_bytes(
        manifest + (b" " if fault == "changed-manifest" else b"")
    )
    before = ProcessSnapshot(METHOD, "1" * 64)
    after = ProcessSnapshot(
        METHOD, ("0" if fault == "restarted" else "1") * 64, "2" * 64, str(weights), 9 * 1024**2
    )
    monkeypatch.setattr(process, "snapshot_ollama_process", lambda _base, **_kw: after)
    assert process.finish_ollama_process_memory(BASE, digest, before) == (
        memory() if fault is None else None
    )


def test_linux_listener_parser_requires_one_owner_at_the_exact_address():
    line = 'LISTEN 0 4096 127.0.0.1:11438 0.0.0.0:* users:(("ollama",pid=311,fd=3))'
    assert process._linux_listener(line, 11438) == 311
    for invalid in (line.replace("127.0.0.1:", "0.0.0.0:"), line + "\n" + line, ""):
        with pytest.raises(ValueError):
            process._linux_listener(invalid, 11438)


@pytest.mark.parametrize("opt_in, single_model", [(False, True), (True, True), (True, False)])
def test_native_capture_adds_no_requests_and_preserves_the_sampler(
    monkeypatch, opt_in, single_model
):
    target = model("small", "a")
    identity = {"name": target.model, "digest": "a" * 64}
    calls = []
    probes = []
    rows = [identity] if single_model else [identity, {"name": "different"}]
    packets = {
        "/api/tags": {"models": [identity]},
        "/api/chat": {
            "model": target.model,
            "done": True,
            "done_reason": "stop",
            "message": {"role": "assistant", "content": "ok"},
            "prompt_eval_count": 10,
            "eval_count": 2,
            "load_duration": 3,
        },
        "/api/ps": {"models": rows},
    }

    def handler(request):
        calls.append(
            (
                request.method,
                request.url.path,
                json.loads(request.content) if request.content else None,
            )
        )
        return httpx.Response(200, json=packets[request.url.path])

    def before(_base):
        probes.append("before")
        return ProcessSnapshot(METHOD, "1" * 64)

    def after(_base, digest, _first):
        assert digest == "a" * 64
        probes.append("after")
        return memory()

    monkeypatch.setattr(transport, "snapshot_ollama_process", before)
    monkeypatch.setattr(transport, "finish_ollama_process_memory", after)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = transport.generate_ollama(
            target,
            prompt_for_case(target.model, case(), "generic"),
            client,
            measure_process_memory=opt_in,
        )
    assert [(verb, endpoint) for verb, endpoint, _ in calls] == [
        ("GET", "/api/tags"),
        ("POST", "/api/chat"),
        ("GET", "/api/ps"),
    ]
    assert calls[1][2]["options"]["num_ctx"] == 4096
    assert probes == (
        ["before", "after"] if opt_in and single_model else ["before"] if opt_in else []
    )
    assert result.ollama_deployment is not None
    assert result.ollama_deployment.process_memory == (
        memory() if opt_in and single_model else None
    )


def _report(suite, models, outputs, layers):
    rows = [
        observe_case(
            model=target,
            case=item,
            variant="generic",
            trial=1,
            retain_response=True,
            generate=lambda model, _prompt: Generation(
                outputs[model.id],
                20,
                returned_model=model.model,
                origin="ollama-native-v1-stop",
                ollama_deployment=capture_ollama_deployment(
                    model.revision,
                    {},
                    {},
                    process_memory=memory(layers[model.id]),
                ),
            ),
        )
        for item in suite.cases
        for target in models
    ]
    return {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "model_targets_sha256": content_hash([asdict(target) for target in models]),
        "results": [row.to_dict() for row in rows],
        "summary": summarise(rows),
        "qualified": False,
        "auto_promoted": False,
        PROCESS_PROFILE_KEY: process_memory_profile(),
    }


def test_frozen_specialist_and_reviewer_evidence_retains_coverage_and_rejects_aliases():
    suite = RoleSuite("protected-fixture", (case(),))
    targets = [model("subject-a", "a"), model("subject-b", "b")]
    evidence = dict.fromkeys(
        ("candidate_package", "gold_review", "dataset_card", "deployment_bindings", "review_bundle")
    )
    plan = freeze_atomic_experiment(
        suite,
        targets,
        variants=("generic",),
        repeat=1,
        shuffle_seed=42,
        evidence=evidence,
        measure_process_memory=True,
    )
    report = _report(
        suite, targets, {"subject-a": "ok", "subject-b": "x"}, {"subject-a": "c", "subject-b": "d"}
    )
    report["experiment_plan_sha256"] = plan["plan_sha256"]
    audit = audit_atomic_experiment(plan, report, suite, targets, evidence=evidence)
    assert all(row["attempts_with_process_memory"] == 1 for row in audit["cohorts"])
    assert audit["ollama_deployment"] == report["summary"]["ollama_deployment"]
    assert audit["qualified"] is False
    changed = {key: value for key, value in report.items() if key != PROCESS_PROFILE_KEY}
    with pytest.raises(InvalidInputError, match="frozen experiment"):
        audit_atomic_experiment(plan, changed, suite, targets, evidence=evidence)

    bundle = build_reviewer_bundle(
        report, suite, targets, first="subject-a", second="subject-b", variants=("generic",)
    )
    assert bundle["subject_model_layers"] == {"subject-a": "c" * 64, "subject-b": "d" * 64}
    review_suite, _, _ = reviewer_suite(bundle)
    reviewer = model("peer", "e", "judge")
    reviewed = _report(review_suite, [reviewer], {"peer": '{"choice":"A"}'}, {"peer": "f"})
    reviewed["review_bundle_sha256"] = bundle["bundle_sha256"]
    calibration = calibrate_reviewers(bundle, reviewed, [reviewer], variants=("generic",))
    (peer,) = calibration["reviewers"]
    assert peer["observed_wrong_answer_approvals"] == 1
    assert peer["measurements"]["ollama_deployment"]["process_memory"][0]["reported"] == 2
    assert calibration["deployment_qualified"] is False
    with pytest.raises(InvalidInputError, match="own source answer"):
        calibrate_reviewers(
            bundle, reviewed, [model("renamed", "a", "judge")], variants=("generic",)
        )
    alias = _report(review_suite, [reviewer], {"peer": '{"choice":"A"}'}, {"peer": "c"})
    alias["review_bundle_sha256"] = bundle["bundle_sha256"]
    with pytest.raises(InvalidInputError, match="observed source model layer"):
        calibrate_reviewers(bundle, alias, [reviewer], variants=("generic",))
