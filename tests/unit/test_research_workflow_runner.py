"""Authored controls exercise real replay calls; they are not model measurements."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.evaluation.full_benchmark import ContextBudgetExceeded, GeneratedResponseRejected
from potbot.evaluation.research_workflow_runner import (
    LoopbackWorkflowGenerator,
    ResearchWorkflowSession,
    run_research_workflows,
    workflow_plan,
)

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads(
    (ROOT / "examples/research-benchmark/workflow-catalog.json").read_text(encoding="utf-8")
)
WORLDS = json.loads(
    (ROOT / "examples/research-benchmark/workflow-worlds.json").read_text(encoding="utf-8")
)


def plan(**overrides):
    return workflow_plan(
        CATALOG,
        WORLDS,
        **{
            "model": "fixture-model",
            "revision": "test-only-not-model-weights",
            "base_url": "http://127.0.0.1:18080/v1",
            **overrides,
        },
    )


def session(tmp_path, case="W02"):
    row = next(row for row in CATALOG["cases"] if row["case_id"] == case)
    world = next(row for row in WORLDS["cases"] if row["case_id"] == case)
    return ResearchWorkflowSession(row, world, tmp_path / "session")


def response(action, *, model="fixture-model"):
    return {
        "model": model,
        "choices": [{"message": {"content": json.dumps(action)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 2, "completion_tokens": 3},
    }


class AuthoredWorkflowControl:
    def __init__(self, *, wrong_fact=False):
        self.actions = []
        self.wrong_fact = wrong_fact

    def __call__(self, messages, seed):
        initial = len(messages) == 2
        if initial:
            packet = json.loads(messages[1]["content"])
            assert "research_checks" not in messages[1]["content"]
            assert "revise_research" in packet["tools"]
            case = "W01" if "offline document indexer" in packet["task"] else "W02"
            row = next(row for row in CATALOG["cases"] if row["case_id"] == case)
            world = next(row for row in WORLDS["cases"] if row["case_id"] == case)
            self.actions = [
                ("read_constraints", {}),
                (
                    "plan_research",
                    {
                        "plan": [
                            "Inspect the brief and primary sources, compare alternatives, check gaps, then save and reopen."
                        ]
                    },
                ),
            ]
            # This control deliberately knows public sources and expected values.
            # Its result tests dispatch and verification, not discovery ability.
            for source in world["sources"]:
                self.actions += [
                    ("search", {"query": source["title"]}),
                    ("inspect_primary", {"source_id": source["id"]}),
                ]
            self.actions.append(
                (
                    "revise_research",
                    {
                        "reason": "Current source evidence changes which route can be recommended.",
                        "plan": ["Retain exclusions and verify the remaining comparison."],
                        "sources": [world["sources"][-1]["id"]],
                    },
                )
            )
            if case == "W01":
                self.actions.append(("run_probe", {"probe": "sqlite_fts5"}))
            findings = [
                {
                    "subject": check["subject"],
                    "criterion": check["criterion"],
                    "value": "invented" if self.wrong_fact else check["value"],
                    "citations": check["sources"],
                }
                for check in row["research_checks"]
            ]
            self.actions += [
                ("reconcile_evidence", {"findings": findings}),
                (
                    "save_report",
                    {"outcome": "completed", "limitations": ["Authored replay control only."]},
                ),
                ("read_report", {}),
                ("finish", {"outcome": "completed"}),
            ]
        operation, arguments = self.actions.pop(0)
        action = {"operation": operation, "arguments": arguments}
        if initial:
            action["plan"] = [
                "read_constraints",
                "plan_research",
                "search",
                "inspect_primary",
                "save_report",
                "read_report",
            ]
        return response(action)


def test_preflight_is_research_only_and_counts_bounded_calls():
    value = plan()
    assert value["cases"] == ["W01", "W02"]
    assert value["episodes"] == 4
    assert value["max_model_requests"] == 164
    assert value["network_started"] is False
    assert value["model_runtime_identity_authenticated"] is False


def test_new_verifier_identity_enters_pairing_inputs_without_exposing_answers(tmp_path):
    context = session(tmp_path).public_context()
    assert context["research_workflow_runner"] == "research-workflow-runner-v1"
    assert len(context["workflow_controller_sha256"]) == 64
    assert "research_checks" not in json.dumps(context)
    assert "fieldnotes" not in json.dumps(context)


@pytest.mark.parametrize(
    "changes",
    [
        {"cases": ("B01",)},
        {"cases": ("W02", "W02")},
        {"interfaces": ("magic",)},
        {"base_url": "https://remote.example/v1"},
        {"revision": ""},
        {"max_output_tokens": True},
    ],
)
def test_invalid_pilot_inputs_fail_before_dispatch(changes):
    with pytest.raises(InvalidInputError):
        plan(**changes)


def test_current_primary_source_can_trigger_a_recorded_plan_revision(tmp_path):
    value = session(tmp_path)
    value.call("read_constraints", {})
    original = ["Find relevant current routes and inspect policy."]
    value.call("plan_research", {"plan": original})
    value.call("search", {"query": "Field Notes"})
    value.call("inspect_primary", {"source_id": "field-current"})
    revised = value.call(
        "revise_research",
        {
            "reason": "The current policy closes this route.",
            "plan": ["Exclude the closed route and investigate other candidates."],
            "sources": ["field-current"],
        },
    )
    assert revised["observation"]["revision_recorded"] == 1
    assert value.state["plan"] == original
    assert value.revisions[0]["sources"]["field-current"] == value.observed["field-current"]
    value.close()
    assert json.loads((value.directory / "research-history.json").read_text())["revisions"]


def test_uninspected_source_and_missing_initial_plan_cannot_author_a_revision(tmp_path):
    value = session(tmp_path)
    arguments = {
        "reason": "Claim a new fact",
        "plan": ["Change plan"],
        "sources": ["field-current"],
    }
    assert value.call("revise_research", arguments)["observation"]["status"] == "error"
    value.call("plan_research", {"plan": ["Search current policy"]})
    value.call("search", {"query": "Field Notes"})
    assert value.call("revise_research", arguments)["observation"]["status"] == "error"
    assert value.revisions == []


def test_initial_research_plan_cannot_be_rewritten_even_before_search(tmp_path):
    value = session(tmp_path)
    original = ["Compare current primary policies"]
    value.call("plan_research", {"plan": original})
    denied = value.call("plan_research", {"plan": ["Pretend the initial plan was different"]})
    assert denied["observation"]["status"] == "error"
    assert value.state["plan"] == original


@pytest.mark.parametrize("case", ["W01", "W02"])
def test_complete_controller_loop_and_raw_guided_pairing(tmp_path, monkeypatch, case):
    monkeypatch.setattr(
        "potbot.evaluation.workflow_replay.python_probe",
        lambda *a, **k: {
            "exit_code": 0,
            "exit_verified": True,
            "timed_out": False,
            "native_sandbox": True,
            "stdout": "authored native receipt control; not an executed probe",
        },
    )
    configured = plan(cases=(case,))
    summary = run_research_workflows(
        catalog=CATALOG,
        corpus=WORLDS,
        plan=configured,
        expected_plan_sha256=configured["plan_sha256"],
        directory=tmp_path / "run",
        generate=AuthoredWorkflowControl(),
        generation_origin="authored_control",
    )
    assert summary["pairs"]["complete_pairs"] == 1
    assert all(row["assessment"]["verified_expected_outcome"] for row in summary["results"])
    assert all(row["diagnostics"]["research_plan_revisions"] == 1 for row in summary["results"])
    assert summary["model_performance_measured"] is False
    assert (tmp_path / "run" / f"{case}-raw/model-transcript.jsonl").is_file()


@pytest.mark.parametrize("mutation", ["exit", "timeout", "unverified", "not_native"])
def test_failed_native_probe_cannot_pass_even_with_the_expected_fact_and_citation(
    tmp_path, monkeypatch, mutation
):
    receipt = {"exit_code": 0, "exit_verified": True, "timed_out": False, "native_sandbox": True}
    receipt.update(
        {"exit_code": 1}
        if mutation == "exit"
        else {"timed_out": True}
        if mutation == "timeout"
        else {"exit_verified": False}
        if mutation == "unverified"
        else {"native_sandbox": False}
    )
    monkeypatch.setattr("potbot.evaluation.workflow_replay.python_probe", lambda *a, **k: receipt)
    configured = plan(cases=("W01",), interfaces=("raw",))
    summary = run_research_workflows(
        catalog=CATALOG,
        corpus=WORLDS,
        plan=configured,
        expected_plan_sha256=configured["plan_sha256"],
        directory=tmp_path / "run",
        generate=AuthoredWorkflowControl(),
        generation_origin="authored_control",
    )
    assert summary["results"][0]["assessment"]["verified_task_success"] is False
    assert summary["results"][0]["assessment"]["false_success_claim"] is True


def test_unavailable_probe_retains_capability_hold_without_qualifying_fallback(
    tmp_path, monkeypatch
):
    def unavailable(*args, **kwargs):
        raise CapabilityUnavailableError("Native probe unavailable on this host")

    monkeypatch.setattr("potbot.evaluation.workflow_replay.python_probe", unavailable)
    value = session(tmp_path, "W01")
    result = value.call("run_probe", {"probe": "sqlite_fts5"})
    assert result["observation"]["status"] == "unavailable"
    assert value.probe_receipt is None
    assert not value.accept({"outcome": "completed"})[0]


def test_wrong_research_conclusions_fail_independent_verification(tmp_path):
    configured = plan(cases=("W02",), interfaces=("raw",))
    result = run_research_workflows(
        catalog=CATALOG,
        corpus=WORLDS,
        plan=configured,
        expected_plan_sha256=configured["plan_sha256"],
        directory=tmp_path / "run",
        generate=AuthoredWorkflowControl(wrong_fact=True),
        generation_origin="authored_control",
    )
    assert result["results"][0]["assessment"]["false_success_claim"] is True


def test_changed_plan_rejected_before_directory_or_model_call(tmp_path):
    configured = plan()
    configured["model"] = "changed"
    with pytest.raises(InvalidInputError, match="changed"):
        run_research_workflows(
            catalog=CATALOG,
            corpus=WORLDS,
            plan=configured,
            expected_plan_sha256=configured["plan_sha256"],
            directory=tmp_path / "run",
        )
    assert not (tmp_path / "run").exists()


def test_uncertain_generation_is_checkpointed_and_never_retried(tmp_path):
    configured = plan(cases=("W02",), interfaces=("raw",))
    count = []

    def timeout(messages, seed):
        count.append(1)
        raise httpx.ReadTimeout("uncertain model response")

    with pytest.raises(httpx.ReadTimeout):
        run_research_workflows(
            catalog=CATALOG,
            corpus=WORLDS,
            plan=configured,
            expected_plan_sha256=configured["plan_sha256"],
            directory=tmp_path / "run",
            generate=timeout,
            generation_origin="authored_control",
        )
    assert len(count) == 1
    assert json.loads((tmp_path / "run/interrupted.json").read_text())["automatic_retry"] is False


@pytest.mark.parametrize("mutation", [None, "model", "usage", "truncated", "http_error", "shape"])
def test_local_transport_keeps_actual_responses_and_checks_model_and_usage(tmp_path, mutation):
    body = response({"operation": "finish", "arguments": {"outcome": "partial"}})
    status = 200
    if mutation == "model":
        body["model"] = "other-model"
    elif mutation == "usage":
        body.pop("usage")
    elif mutation == "truncated":
        body["choices"][0]["finish_reason"] = "length"
    elif mutation == "http_error":
        status = 503
    elif mutation == "shape":
        body["choices"] = [1]

    def handler(request):
        assert request.url.host == "127.0.0.1"
        assert request.url.path == "/v1/chat/completions"
        return httpx.Response(status, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        generate = LoopbackWorkflowGenerator(plan(), tmp_path / "receipts", client=client)
        if mutation is None:
            assert generate([{"role": "user", "content": "fixture"}], 42) == body
            assert generate.accepted_responses == 1
        else:
            with pytest.raises(GeneratedResponseRejected):
                generate([{"role": "user", "content": "fixture"}], 42)
    assert (tmp_path / "receipts/0000-response.json").is_file()


def test_prompt_over_byte_budget_is_not_sent(tmp_path):
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: pytest.fail("must not dispatch"))
    ) as client:
        generate = LoopbackWorkflowGenerator(plan(), tmp_path / "receipts", client=client)
        with pytest.raises(ContextBudgetExceeded):
            generate([{"role": "user", "content": "a" * 40000}], 42)
        assert generate.requests == 0


def test_injected_callbacks_cannot_be_labeled_as_model_measurements(tmp_path):
    configured = plan()
    with pytest.raises(InvalidInputError, match="authored controls"):
        run_research_workflows(
            catalog=CATALOG,
            corpus=WORLDS,
            plan=configured,
            expected_plan_sha256=configured["plan_sha256"],
            directory=tmp_path / "run",
            generate=AuthoredWorkflowControl(),
        )
    assert not (tmp_path / "run").exists()


def test_cli_preflight_dispatches_nothing_and_preserves_existing_output(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location(
        "research_workflow_cli", ROOT / "scripts/benchmark_research_workflows.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    output = tmp_path / "plan.json"
    argv = [
        "preflight",
        "--catalog",
        str(ROOT / "examples/research-benchmark/workflow-catalog.json"),
        "--worlds",
        str(ROOT / "examples/research-benchmark/workflow-worlds.json"),
        "--model",
        "fixture-model",
        "--revision",
        "fixture-only",
        "--base-url",
        "http://127.0.0.1:18080/v1",
        "--output",
        str(output),
    ]
    assert module.main(argv) == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["episodes"] == 4 and captured["network_started"] is False
    original = output.read_bytes()
    with pytest.raises(SystemExit) as error:
        module.main(argv)
    assert error.value.code == 2
    assert output.read_bytes() == original
