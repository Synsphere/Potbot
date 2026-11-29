"""Exercise the actual benchmark entry point with bounded fixture transport."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, RoleCase, RoleSuite
from potbot.models.hosted_policy import HostedPolicy, RateRule
from scripts import benchmark_agentic_models as benchmark
from scripts import benchmark_agentic_repeats as repeats

START = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def prepared_files(tmp_path):
    suite = RoleSuite(
        "scheduled-fixture",
        (RoleCase("triage", "triage", "Categorise safe work", "json_subset", {"route": "local"}),),
    )
    model = ModelTarget(
        "fixture", "test-model", "hosted", ("triage",), "unknown", provider="openai"
    )
    policy = HostedPolicy(
        allow_prompt_disclosure=True, rules=(RateRule("openai", "test-model", 1000000, 2000000),)
    )
    suite_path, models, rates = (
        tmp_path / name for name in ("suite.json", "models.json", "rates.json")
    )
    suite_path.write_text(json.dumps(asdict(suite)), encoding="utf-8")
    models.write_text(
        json.dumps({"schema_version": 1, "models": [asdict(model)]}), encoding="utf-8"
    )
    rates.write_text(json.dumps(policy.to_dict()), encoding="utf-8")
    root = tmp_path / "repeats"
    args = [
        "prepare",
        "--directory",
        str(root),
        "--suite",
        str(suite_path),
        "--models",
        str(models),
        "--provider-policy",
        str(rates),
        "--start",
        START.isoformat(),
        "--interval-minutes",
        "60",
        "--slots",
        "2",
        "--variants",
        "generic",
        "--calls-per-run",
        "1",
        "--calls-total",
        "2",
        "--cost-per-run",
        "10000",
        "--cost-total",
        "20000",
        "--confirm-prompt-disclosure",
        "--allow-paid",
    ]
    return root, args


@pytest.fixture
def costs(monkeypatch):
    calls = []

    class FakeTransport:
        def __init__(self, **_kwargs):
            pass

        def request(self, model, prompt):
            calls.append(model.id)
            return Generation('{"route":"local"}', 5, returned_model=model.model)

    monkeypatch.setattr(benchmark, "BenchmarkTransport", FakeTransport)
    return calls


def prepare(files, capsys):
    path, setup = files
    assert repeats.main(setup) == 0
    return path, json.loads(capsys.readouterr().out)["schedule_sha256"]


def test_each_slot_runs_once_via_original_benchmark_and_keeps_a_single_json_summary(
    prepared_files, capsys, costs, monkeypatch
):
    root, pin = prepare(prepared_files, capsys)
    assert costs == []
    assert repeats.tick(root, pin, now=START - timedelta(seconds=1))["status"] == "not_due"
    original_tick = repeats.tick

    def run_today(directory, expected_pin):
        return original_tick(directory, expected_pin, now=START)

    monkeypatch.setattr(repeats, "tick", run_today)
    assert repeats.main(["tick", "--directory", str(root), "--expected-pin", pin]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "completed"
    assert original_tick(root, pin, now=START)["status"] == "already_processed"
    second = original_tick(root, pin, now=START + timedelta(hours=1))
    assert second["status"] == "completed" and second["run_id"] != first["run_id"]
    expired = original_tick(root, pin, now=START + timedelta(hours=2))
    assert expired["status"] == "expired" and expired["claims"] == 2
    assert expired["reserved_paid_call_ceiling"] == 2
    assert expired["reserved_cost_ceiling_microunits"] == 20000
    assert costs == ["fixture", "fixture"]
    for row in (first, second):
        run = root / "runs" / row["run_id"]
        report = (run / "report.json").read_bytes()
        assert repeats._digest(report) == row["report_sha256"]
        assert json.loads(report)["hosted_attempted_calls"] == 1
        attempts = (run / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(record)["phase"] for record in attempts] == [
            "possibly_dispatched",
            "terminal",
        ]


def test_schedule_refuses_underfunded_totals_and_unapproved_disclosure(prepared_files, capsys):
    root, args = prepared_files
    short = args[:]
    short[short.index("--calls-total") + 1] = "1"
    with pytest.raises(SystemExit):
        repeats.main(short)
    assert not root.exists()
    with pytest.raises(SystemExit):
        repeats.main([value for value in args if value != "--confirm-prompt-disclosure"])
    assert not (root / "repeat-plan.json").exists()
    assert capsys.readouterr().out == ""


def test_modified_input_and_wrong_plan_pin_do_not_admit_the_slot(prepared_files, capsys, costs):
    root, pin = prepare(prepared_files, capsys)
    with pytest.raises(InvalidInputError, match="approved pin"):
        repeats.tick(root, "0" * 64, now=START)
    frozen = root / "inputs" / "suite.json"
    frozen.write_bytes(frozen.read_bytes() + b"\n")
    with pytest.raises(InvalidInputError, match="input changed"):
        repeats.tick(root, pin, now=START)
    assert costs == []
    assert len((root / "ledger.jsonl").read_bytes().splitlines()) == 1


def test_runner_reservation_still_rejects_a_too_small_monetary_ceiling(
    prepared_files, capsys, costs
):
    path, setup = prepared_files
    setup[setup.index("--cost-per-run") + 1] = "1"
    root, pin = prepare((path, setup), capsys)
    result = repeats.tick(root, pin, now=START)
    assert result["status"] == "held" and result["report_sha256"] is None
    assert result["reserved_cost_ceiling_microunits"] == 1
    assert costs == []


def test_crash_holds_original_slot_and_blocks_following_work(prepared_files, capsys, monkeypatch):
    root, pin = prepare(prepared_files, capsys)
    calls = []

    def interrupted(*args, **kwargs):
        calls.append(1)
        raise KeyboardInterrupt

    monkeypatch.setattr(benchmark, "main", interrupted)
    with pytest.raises(KeyboardInterrupt):
        repeats.tick(root, pin, now=START)
    assert repeats.tick(root, pin, now=START)["status"] == "held"
    next_due = repeats.tick(root, pin, now=START + timedelta(hours=1))
    assert next_due["status"] == "held" and next_due["slot"] == 0
    assert next_due["reserved_paid_call_ceiling"] == 1
    assert calls == [1]


def test_uncertain_runner_result_preserves_report_and_does_not_repeat(
    prepared_files, capsys, monkeypatch
):
    root, pin = prepare(prepared_files, capsys)
    requests = []

    class LostReply:
        def __init__(self, **_kwargs):
            pass

        def request(self, *_args):
            requests.append(1)
            raise TimeoutError

    monkeypatch.setattr(benchmark, "BenchmarkTransport", LostReply)
    first = repeats.tick(root, pin, now=START)
    assert first["status"] == "held" and first["report_sha256"]
    assert repeats.tick(root, pin, now=START + timedelta(hours=1))["status"] == "held"
    assert requests == [1]


def test_concurrent_timer_cannot_dispatch_twice(prepared_files, capsys, monkeypatch):
    root, pin = prepare(prepared_files, capsys)
    entered, finish = threading.Event(), threading.Event()

    class SlowReply:
        def __init__(self, **_kwargs):
            pass

        def request(self, model, _prompt):
            entered.set()
            assert finish.wait(timeout=10)
            return Generation('{"route":"local"}', 5, returned_model=model.model)

    monkeypatch.setattr(benchmark, "BenchmarkTransport", SlowReply)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(repeats.tick, root, pin, now=START)
        try:
            assert entered.wait(timeout=10)
            assert repeats.tick(root, pin, now=START)["status"] == "busy"
        finally:
            finish.set()
        assert first.result(timeout=10)["status"] == "completed"


def test_missed_windows_are_not_backfilled(prepared_files, capsys, costs):
    root, pin = prepare(prepared_files, capsys)
    latest = repeats.tick(root, pin, now=START + timedelta(hours=1))
    assert latest["slot"] == 1 and latest["claims"] == 1
    assert repeats.tick(root, pin, now=START)["status"] == "missed"
    assert len(costs) == 1
