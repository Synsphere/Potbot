"""Refinement controls prompted by retained first-pass failures, not model scores."""

import json

import pytest

from potbot.evaluation.benchmark_session import ReplayError
from potbot.evaluation.small_model_research import (
    SmallResearchSession,
    action_schema,
    discovery_operations,
    stagnation_state,
    validate,
)
from tests.unit.test_small_model_research import AuthoredProcedureControl, response, run, session


def test_refined_inspection_excludes_already_read_sources(tmp_path):
    value = session(tmp_path, "W01")
    value.refined_profile = True
    value.call("read_constraints", {})
    assert discovery_operations(value) == ["search"]
    value.call("search", {"query": "offline document indexer"})
    assert "search" not in discovery_operations(value)
    schema = action_schema(value, ["inspect_primary"])
    with pytest.raises(ReplayError):
        validate({"operation": "inspect_primary", "arguments": {"source_id": "project"}}, schema)
    assert (
        "project-lock"
        in schema["oneOf"][0]["properties"]["arguments"]["properties"]["source_id"]["enum"]
    )


def test_unknown_field_still_obeys_the_recorders_citation_contract(tmp_path):
    value = session(tmp_path)
    value.refined_profile = True
    value.call("read_constraints", {})
    schema = action_schema(value, ["reconcile_evidence"])
    action = {
        "operation": "reconcile_evidence",
        "arguments": {
            "findings": [
                {
                    "subject": "meadow",
                    "criterion": "sound_fit",
                    "value": None,
                    "citations": [],
                }
            ]
        },
    }
    with pytest.raises(ReplayError):
        validate(action, schema)
    action["arguments"]["findings"][0]["citations"] = ["artist-brief"]
    validate(action, schema)
    assert (
        value.call("reconcile_evidence", action["arguments"])["observation"]["findings_recorded"]
        == 1
    )


def test_repeating_a_search_is_not_evidence_progress(tmp_path):
    value = session(tmp_path)
    value.refined_profile = True
    value.call("read_constraints", {})
    value.call("search", {"query": "Sussex venues"})
    first = stagnation_state(value)
    value.call("search", {"query": "Sussex venues"})
    assert stagnation_state(value) == first


class RefinedAuthoredControl(AuthoredProcedureControl):
    def __call__(self, messages, seed, *, schema, max_tokens):
        packet = json.loads(messages[1]["content"])
        assert packet["procedure_profile"] == "staged-512-v2"
        if "subjects" in schema.get("properties", {}) or "requested_field" in packet:
            return super().__call__(messages, seed, schema=schema, max_tokens=max_tokens)
        allowed = [s["properties"]["operation"]["const"] for s in schema["oneOf"]]
        if allowed == ["save_report"]:
            return super().__call__(messages, seed, schema=schema, max_tokens=max_tokens)
        inspected = {s["id"] for s in packet["inspected_evidence"]}
        if "inspect_primary" in allowed:
            option = next(
                s
                for s in schema["oneOf"]
                if s["properties"]["operation"]["const"] == "inspect_primary"
            )
            key = option["properties"]["arguments"]["properties"]["source_id"]["enum"][0]
            return response({"operation": "inspect_primary", "arguments": {"source_id": key}})
        if "run_probe" in allowed:
            return response({"operation": "run_probe", "arguments": {"probe": "sqlite_fts5"}})
        needed = (
            {s for c in self.row["research_checks"] for s in c["sources"]}
            - inspected
            - {"native-probe"}
        )
        if needed or not packet["progress"]["searched"]:
            source = next(s for s in self.world["sources"] if s["id"] in needed)
            return response({"operation": "search", "arguments": {"query": source["title"]}})
        return response({"operation": "begin_findings", "arguments": {}})


@pytest.mark.parametrize("case", ["W01", "W02"])
def test_refined_procedure_can_pass_the_unchanged_grader(tmp_path, monkeypatch, case):
    monkeypatch.setattr(
        "potbot.evaluation.workflow_replay.python_probe",
        lambda *a, **k: {
            "exit_code": 0,
            "exit_verified": True,
            "timed_out": False,
            "native_sandbox": True,
            "stdout": "Explicit authored simulated probe, not a model or native measurement.",
        },
    )
    value = run(tmp_path, RefinedAuthoredControl(case), case=case, profile="staged-512-v2")
    assert value["assessment"]["verified_task_success"]
    assert value["assessment"]["supported_finding_fraction"] == 1


def test_one_definite_tool_failure_is_corrected_without_losing_findings(tmp_path, monkeypatch):
    original = SmallResearchSession.tool_reconcile_evidence
    attempts = []

    def fail_once(self, arguments):
        attempts.append(arguments)
        if len(attempts) == 1:
            raise ReplayError("Authored definite local validation error; correct the field")
        return original(self, arguments)

    monkeypatch.setattr(SmallResearchSession, "tool_reconcile_evidence", fail_once)
    value = run(tmp_path, RefinedAuthoredControl("W02"), profile="staged-512-v2")
    errors = [
        r
        for r in value["tool_receipts"]
        if r["call"]["operation"] == "reconcile_evidence" and r["call"]["status"] == "error"
    ]
    assert len(errors) == 1 and value["assessment"]["verified_task_success"]
    assert value["diagnostics"]["report_reopened"]


def test_failed_tool_corrections_stop_with_an_honest_tool_failure(tmp_path, monkeypatch):
    attempts = []

    def fail(self, arguments):
        attempts.append(arguments)
        raise ReplayError("Authored local validation error")

    monkeypatch.setattr(SmallResearchSession, "tool_reconcile_evidence", fail)
    value = run(tmp_path, RefinedAuthoredControl("W02"), profile="staged-512-v2")
    assert len(attempts) == 2 and value["terminal"] == "finding_validation_failed"
    assert not value["diagnostics"]["report_saved"]


class NoProbeAuthoredControl(RefinedAuthoredControl):
    def __call__(self, messages, seed, *, schema, max_tokens):
        packet = json.loads(messages[1]["content"])
        options = schema.get("oneOf", [])
        allowed = [s["properties"]["operation"]["const"] for s in options]
        if "begin_findings" in allowed:
            inspected = {s["id"] for s in packet["inspected_evidence"]}
            needed = (
                {s for c in self.row["research_checks"] for s in c["sources"]}
                - inspected
                - {"native-probe"}
            )
            if needed:
                source = next(s for s in self.world["sources"] if s["id"] in needed)
                return response({"operation": "search", "arguments": {"query": source["title"]}})
            return response({"operation": "begin_findings", "arguments": {}})
        return super().__call__(messages, seed, schema=schema, max_tokens=max_tokens)


def test_required_probe_fallback_is_explicitly_controller_owned(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "potbot.evaluation.workflow_replay.python_probe",
        lambda *a, **k: {
            "exit_code": 0,
            "exit_verified": True,
            "timed_out": False,
            "native_sandbox": True,
            "stdout": "Explicit simulated unit probe, not native/model measurement.",
        },
    )
    value = run(tmp_path, NoProbeAuthoredControl("W01"), case="W01", profile="staged-512-v2")
    assert value["assessment"]["verified_task_success"]
    controller_operations = [
        value["tool_receipts"][i]["call"]["operation"] for i in value["controller_call_indices"]
    ]
    assert "run_probe" in controller_operations


def test_failed_required_probe_never_becomes_successful_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "potbot.evaluation.workflow_replay.python_probe",
        lambda *a, **k: {
            "exit_code": 1,
            "exit_verified": True,
            "timed_out": False,
            "native_sandbox": True,
            "stdout": "Explicit simulated failing unit probe.",
        },
    )
    value = run(tmp_path, NoProbeAuthoredControl("W01"), case="W01", profile="staged-512-v2")
    assert value["diagnostics"]["native_probe_passed"] is False
    assert value["assessment"]["verified_task_success"] is False
