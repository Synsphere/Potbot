"""Exercise the Home comparison with the real frozen runner and fixture model replies."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot import service
from potbot.controller.model_route_bindings import worker_admission_identity
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, RoleCase, RoleSuite
from potbot.evaluation.checked_synthesis_bench import FACT_GRADER, QWEN_WORKFLOW_PREPARED
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers.contracts import OLLAMA_CPU_ORIGIN
from scripts import benchmark_agentic_models as benchmark
from scripts import benchmark_agentic_repeats as repeats
from scripts import benchmark_home_rechecks as rechecks

START = datetime(2026, 1, 2, tzinfo=UTC)
FACTS = {"kind": "counts", "labels": ["ready", "held"], "values": ["held", "ready", "held"]}
ANSWER = '{"counts":{"ready":1,"held":2}}'


def prepared_schedule(tmp_path, capsys, *, start=START, slots=2):
    suite = RoleSuite(
        "home-recheck-development",
        (
            RoleCase(
                "status-count",
                "synthesis",
                "Count ready and held items.",
                FACT_GRADER,
                None,
                "development",
                {"atomic_kind": "verify_workflow_output", "answer_check": FACTS},
            ),
        ),
    )
    provider = HostedPolicy(
        rules=tuple(
            RateRule("ollama", model, 0, 0, ("reasoning",), None, pin * 64)
            for model, pin in (("qwen2.5-coder:1.5b", "a"), ("qwen3.5:0.8b", "b"))
        )
    )
    targets = [
        ModelTarget(
            id=f"model-{i}",
            model=rule.model,
            backend="loopback_ollama_v1",
            roles=("synthesis",),
            revision=f"sha256:{rule.ollama_manifest_sha256}",
            base_url=OLLAMA_CPU_ORIGIN + "/api",
            max_output_tokens=128,
        )
        for i, rule in enumerate(provider.rules)
    ]
    suite_path, models, experiment = (
        tmp_path / f"{name}.json" for name in ("cases", "models", "experiment")
    )
    for path, value in (
        (suite_path, asdict(suite)),
        (models, {"schema_version": 1, "models": [asdict(model) for model in targets]}),
    ):
        path.write_text(canonical_json(value), encoding="utf-8")
    assert (
        benchmark.main(
            [
                "prepare-experiment",
                "--suite",
                str(suite_path),
                "--models",
                str(models),
                "--output",
                str(experiment),
                "--variants",
                QWEN_WORKFLOW_PREPARED,
            ]
        )
        == 0
    )
    capsys.readouterr()
    root = tmp_path / "repeat"
    assert (
        repeats.main(
            [
                "prepare",
                "--directory",
                str(root),
                "--start",
                start.isoformat(),
                "--interval-minutes",
                "60",
                "--slots",
                str(slots),
                "--suite",
                str(suite_path),
                "--models",
                str(models),
                "--experiment-plan",
                str(experiment),
                "--variants",
                QWEN_WORKFLOW_PREPARED,
                "--confirm-prompt-disclosure",
                "--store-text",
            ]
        )
        == 0
    )
    return root, json.loads(capsys.readouterr().out)["schedule_sha256"], provider


@pytest.fixture
def fixture_replies(monkeypatch):
    calls = []

    class Transport:
        def __init__(self, **_kwargs):
            pass

        def request(self, model, prompt):
            assert prompt.prompt_version == QWEN_WORKFLOW_PREPARED
            assert "prepared_answer" in prompt.user
            calls.append(model.model)
            return Generation(ANSWER, 5, returned_model=model.model)

    monkeypatch.setattr(benchmark, "BenchmarkTransport", Transport)
    return calls


def test_supervised_comparison_stops_between_calls_and_keeps_partial_receipts(
    tmp_path, capsys, fixture_replies
):
    root, pin, _ = prepared_schedule(tmp_path, capsys)
    original = (root / "ledger.jsonl").read_bytes()
    assert repeats.tick(root, pin, now=START, before_claim=lambda _: False)["status"] == "deferred"
    assert (root / "ledger.jsonl").read_bytes() == original and fixture_replies == []
    paused = repeats.tick(root, pin, now=START, attempt_allowed=lambda: not fixture_replies)
    assert paused["status"] == "held" and paused["claims"] == 1
    report = json.loads((root / "runs" / paused["run_id"] / "report.json").read_bytes())
    assert report["execution"]["status"] == "paused_by_service"
    assert report["execution"]["unattempted_primary_attempts"] == 1
    assert len(report["results"]) == 1 and report["results"][0]["score"] == 1
    assert repeats.tick(root, pin, now=START)["status"] == "held"
    assert len(fixture_replies) == 1


def test_auto_admission_matches_the_normal_cpu_policy_and_rejects_paid_plans(tmp_path, capsys):
    root, pin, provider = prepared_schedule(tmp_path, capsys)
    plan = json.loads((root / "repeat-plan.json").read_bytes())
    registration = rechecks.Registration(uuid4(), uuid4(), 2, root, pin, 1024)
    selection = {"provider": "ollama", "role": "reasoning", "model": provider.rules[0].model}
    executor = {"job_type": "model.generate", "selected_models": [selection], "input": {}}
    baseline = {"operation_id": "f" * 64, "runtime_identity_sha256": "e" * 64, "executor": executor}
    baseline["runtime_identity_sha256"] = worker_admission_identity(
        baseline, {"policySha256": provider.fingerprint}
    )
    route = {
        "plan": {
            "answer_check": FACTS,
            "stages": [{}, {}, {"request": {"input": {"max_output_tokens": 128}}}],
        },
        "recipe": {"model": selection["model"]},
        "manifest": {"baseline": baseline},
    }
    rechecks._check_matrix(plan, registration, route, provider)
    with pytest.raises(InvalidInputError, match="bounded local"):
        rechecks._check_matrix(plan | {"allow_paid": True}, registration, route, provider)
    limits = route["plan"]["stages"][2]["request"]["input"]
    limits.update(seed=None, temperature=None, top_p=None)
    rechecks._check_matrix(plan, registration, route, provider)
    limits["top_p"] = 0.5
    with pytest.raises(InvalidInputError, match="admitted Home route"):
        rechecks._check_matrix(plan, registration, route, provider)
    limits["top_p"] = None
    limits["max_output_tokens"] = 384
    with pytest.raises(InvalidInputError, match="local model policy"):
        rechecks._check_matrix(plan, registration, route, provider)


def test_held_route_comparison_requires_an_explicit_boolean_registration(tmp_path):
    profile = tmp_path / "rebenchmark.json"
    item = {
        "anchor_run_id": str(uuid4()),
        "policy_review_id": str(uuid4()),
        "policy_epoch": 2,
        "directory": str(tmp_path),
        "schedule_sha256": "d" * 64,
        "minimum_available_ram_mib": 512,
    }

    def read():
        profile.write_text(
            canonical_json({"schema_version": 1, "checks": [item]}), encoding="utf-8"
        )
        return rechecks.read_registrations(profile)[0]

    assert not read().allow_held_route_recheck
    item["allow_held_route_recheck"] = True
    assert read().allow_held_route_recheck
    for bad in ("true", 1, None):
        item["allow_held_route_recheck"] = bad
        with pytest.raises(InvalidInputError, match="Invalid Home re-benchmark registration"):
            read()


def test_normal_supervisor_starts_the_scoped_worker_for_an_operator_registration(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda: "default")
    workspace, principal = str(uuid4()), str(uuid4())
    policy = str(tmp_path / "provider.json")
    profile = service.service_home() / "rebenchmark.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{}", encoding="utf-8")
    stopped = threading.Event()
    launches = []

    def launch(command, **options):
        launches.append(command[2:])
        assert "POTBOT_ADMIN_DSN" not in options["env"]
        if command[2] == "scripts.benchmark_home_rechecks":
            stopped.set()
        return SimpleNamespace(
            pid=1, poll=lambda: None, terminate=lambda: None, wait=lambda **_: 0, stdout=()
        )

    monkeypatch.setattr(service.subprocess, "Popen", launch)
    config = service.ServiceConfig(workspace, principal, policy)
    assert (
        service._supervise_owned(config, SimpleNamespace(stopped=stopped, check_stop=lambda: None))
        == 0
    )
    assert launches[-1] == [
        "scripts.benchmark_home_rechecks",
        "--workspace-id",
        workspace,
        "--principal-id",
        principal,
        "--schema",
        "potbot",
        "--profile",
        str(profile),
        "--provider-policy",
        policy,
    ]
