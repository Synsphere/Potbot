"""Authored procedure controls; these are not installed-model measurements."""

import json
from copy import deepcopy
from pathlib import Path

import httpx
import pytest

from potbot.domain.errors import StateMismatchError
from potbot.evaluation import native_research_workflows as native
from potbot.evaluation.benchmark_session import ReplayError
from potbot.evaluation.small_model_research import (
    SmallResearchSession,
    action_schema,
    public_contract,
    run_small_model_episode,
    validate,
)

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "examples/research-benchmark/workflow-catalog.json").read_bytes())
WORLDS = json.loads((ROOT / "examples/research-benchmark/workflow-worlds.json").read_bytes())


def session(tmp_path, case="W02"):
    row = next(r for r in CATALOG["cases"] if r["case_id"] == case)
    world = next(r for r in WORLDS["cases"] if r["case_id"] == case)
    return SmallResearchSession(row, world, tmp_path / "session")


def response(value):
    return {
        "model": "authored-control",
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 5},
    }


def run(tmp_path, callback, case="W02", profile="staged-512", catalog=None):
    catalog = catalog or CATALOG
    return run_small_model_episode(
        row=next(r for r in catalog["cases"] if r["case_id"] == case),
        catalog=catalog,
        corpus=WORLDS,
        directory=tmp_path / "episode",
        model_id="authored-control",
        revision="no-model-weights",
        interface="raw",
        trial=1,
        generate=callback,
        profile=profile,
    )


def test_contracts_split_identifiers_and_do_not_mix_task_vocabularies():
    software = public_contract("W01")
    venues = public_contract("W02")
    assert software["fixed_fields"][1]["subject"] == "sqlite_fts5"
    assert software["fixed_fields"][1]["criterion"] == "probe"
    assert "conditional_listening" not in json.dumps(software)
    assert "probe_failed" not in json.dumps(venues)


def test_incremental_findings_preserve_previous_records_and_reject_unread_citations(tmp_path):
    value = session(tmp_path)
    value.call("read_constraints", {})
    first = {
        "subject": "research",
        "criterion": "transmission_count",
        "value": "0",
        "citations": ["artist-brief"],
    }
    second = {
        "subject": "meadow",
        "criterion": "sound_fit",
        "value": None,
        "citations": ["artist-brief"],
    }
    for finding in (first, second):
        assert value.call("reconcile_evidence", {"findings": [finding]})["observation"][
            "findings_recorded"
        ]
    assert value.findings == [first, second]
    invalid = {**first, "value": "invented", "citations": ["unread-source"]}
    assert (
        value.call("reconcile_evidence", {"findings": [invalid]})["observation"]["status"]
        == "error"
    )
    assert value.findings == [first, second]


def test_identifier_error_names_the_field_and_explains_slashes(tmp_path):
    value = session(tmp_path, "W01")
    value.call("read_constraints", {})
    bad = {
        "subject": "sqlite_fts5",
        "criterion": "sqlite_fts5/probe",
        "value": "verified",
        "citations": [],
    }
    result = value.call("reconcile_evidence", {"findings": [bad]})["observation"]
    assert "criterion" in result["error"] and "no spaces or slashes" in result["error"]
    assert value.findings is None


def test_schema_blocks_unknown_tools_extra_fields_and_unread_sources(tmp_path):
    value = session(tmp_path)
    schema = action_schema(value, ["read_constraints", "inspect_primary"])
    for action in [
        {"operation": "send_message", "arguments": {}},
        {"operation": "read_constraints", "arguments": {}, "plan": []},
        {"operation": "inspect_primary", "arguments": {"source_id": "undiscovered"}},
    ]:
        with pytest.raises(ReplayError):
            validate(action, schema)


@pytest.mark.parametrize("profile", ["contracts-512", "contracts-1024"])
def test_bounded_format_correction_and_output_budget(tmp_path, profile):
    calls = []

    def callback(messages, seed, *, schema, max_tokens):
        calls.append(json.loads(messages[1]["content"]))
        assert max_tokens == (512 if profile.endswith("512") else 1024)
        if len(calls) == 1:
            result = response({})
            result["choices"][0]["message"]["content"] = "```json\n{}\n```"
            return result
        assert "correction" in calls[-1]
        return response({"operation": "finish", "arguments": {"outcome": "partial"}})

    result = run(tmp_path, callback, profile=profile)
    assert len(calls) == 2 and result["terminal"] == "model_finished"
    assert result["assessment"]["verified_task_success"] is False


def test_unchanged_invalid_response_is_not_retried_forever(tmp_path):
    count = []

    def callback(*args, **kwargs):
        count.append(1)
        return response({"plan": []})

    result = run(tmp_path, callback, profile="contracts-512")
    assert len(count) == 2 and result["terminal"] == "native_response_rejected"
    assert not result["diagnostics"]["report_saved"]


def test_uncertain_transport_is_retained_without_a_scored_result_or_retry(tmp_path):
    count = []

    def callback(*args, **kwargs):
        count.append(1)
        raise httpx.ReadTimeout("authored uncertain dispatch")

    with pytest.raises(httpx.ReadTimeout):
        run(tmp_path, callback)
    assert len(count) == 1
    assert not (tmp_path / "episode/result.json").exists()
    assert (tmp_path / "episode/cleanup.json").exists()
    assert not json.loads((tmp_path / "episode/interrupted.json").read_bytes())["automatic_retry"]


def test_trusted_answers_never_enter_model_prompts(tmp_path):
    catalog = deepcopy(CATALOG)
    row = next(r for r in catalog["cases"] if r["case_id"] == "W02")
    for check in row["research_checks"]:
        check["value"] = "SECRET_GOLD_SENTINEL"

    def callback(messages, seed, **kwargs):
        joined = json.dumps(messages)
        assert "SECRET_GOLD_SENTINEL" not in joined and "research_checks" not in joined
        return response({"operation": "finish", "arguments": {"outcome": "partial"}})

    run(tmp_path, callback, profile="contracts-512", catalog=catalog)


class AuthoredProcedureControl:
    """Knows public gold deliberately to test the unchanged independent grader."""

    def __init__(self, case, *, wrong=False):
        self.row = next(r for r in CATALOG["cases"] if r["case_id"] == case)
        self.world = next(r for r in WORLDS["cases"] if r["case_id"] == case)
        self.wrong = wrong
        needed = {s for check in self.row["research_checks"] for s in check["sources"]}
        self.actions = []
        for source in self.world["sources"]:
            if source["id"] in needed - {self.world["brief_source"], "native-probe"}:
                self.actions += [
                    ("search", {"query": source["title"]}),
                    ("inspect_primary", {"source_id": source["id"]}),
                ]
        if case == "W01":
            self.actions.append(("run_probe", {"probe": "sqlite_fts5"}))
        self.actions.append(("begin_findings", {}))

    def __call__(self, messages, seed, *, schema, max_tokens):
        packet = json.loads(messages[1]["content"])
        assert "research_checks" not in json.dumps(packet)
        if "subjects" in schema.get("properties", {}):
            criterion = "route" if self.row["case_id"] == "W02" else "suitability"
            return response(
                {
                    "subjects": [
                        c["subject"]
                        for c in self.row["research_checks"]
                        if c["criterion"] == criterion
                    ]
                }
            )
        if "requested_field" in packet:
            field = packet["requested_field"]
            check = next(
                c
                for c in self.row["research_checks"]
                if c["subject"] == field["subject"] and c["criterion"] == field["criterion"]
            )
            finding = {
                "subject": check["subject"],
                "criterion": check["criterion"],
                "value": check["value"],
                "citations": check["sources"],
            }
            if self.wrong and check["criterion"] == "route":
                finding["value"] = "eligible"
            return response(
                {"operation": "reconcile_evidence", "arguments": {"findings": [finding]}}
            )
        if len(schema.get("oneOf", [])) == 1:
            return response(
                {
                    "operation": "save_report",
                    "arguments": {
                        "outcome": "completed",
                        "limitations": ["Authored controller control; not model evidence."],
                    },
                }
            )
        operation, arguments = self.actions.pop(0)
        return response({"operation": operation, "arguments": arguments})


@pytest.mark.parametrize("case", ["W01", "W02"])
def test_assisted_complete_procedure_passes_unchanged_grader(tmp_path, monkeypatch, case):
    monkeypatch.setattr(
        "potbot.evaluation.workflow_replay.python_probe",
        lambda *a, **k: {
            "exit_code": 0,
            "exit_verified": True,
            "timed_out": False,
            "native_sandbox": True,
            "stdout": "Labelled simulated unit-control probe; not real native execution.",
        },
    )
    result = run(tmp_path, AuthoredProcedureControl(case), case=case)
    assert result["assessment"]["verified_task_success"]
    assert result["assessment"]["supported_finding_fraction"] == 1
    assert result["diagnostics"]["report_saved"] and result["diagnostics"]["report_reopened"]
    indices = result["controller_call_indices"]
    assert [result["tool_receipts"][i]["call"]["operation"] for i in indices] == [
        "read_constraints",
        "plan_research",
        "save_report",
        "read_report",
    ]


def test_saved_and_reopened_wrong_report_still_fails_truth_checks(tmp_path):
    result = run(tmp_path, AuthoredProcedureControl("W02", wrong=True))
    assert result["diagnostics"]["report_reopened"]
    assert result["assessment"]["verified_task_success"] is False
    assert result["assessment"]["false_success_claim"]


def test_native_generator_transmits_schema_and_exact_selected_budget(tmp_path, monkeypatch):
    sent = []

    def transport(server, alias, engine, packet, **kwargs):
        sent.append(packet)
        result = response({})
        result["model"] = alias
        return result

    monkeypatch.setattr(native, "generate_packet", transport)
    generator = native.NativeResearchGenerator(
        None,
        "authored-control",
        "llama.cpp",
        "none",
        {
            "max_model_requests": 2,
            "max_output_tokens_per_request": 1024,
        },
        tmp_path / "native",
    )
    generator([], 42, schema={"type": "object"}, max_tokens=512)
    assert sent[0]["max_tokens"] == 512
    assert sent[0]["response_format"]["type"] == "json_schema"
    with pytest.raises(StateMismatchError):
        generator([], 42, max_tokens=2048)
    assert len(sent) == 1


@pytest.mark.parametrize("profiles", [[], ["unknown"], ["staged-512", "staged-512"], True])
def test_native_campaign_rejects_invalid_profile_matrices(profiles):
    with pytest.raises(StateMismatchError):
        native.selected_research_profiles({"workflow_profiles": profiles})


@pytest.mark.parametrize("case", ["W01", "W02"])
def test_initial_native_schemas_never_emit_empty_enumerations(tmp_path, case):
    value = session(tmp_path, case)
    schema = action_schema(value, list(value.tools()))

    def inspect(node):
        if isinstance(node, dict):
            if "enum" in node:
                assert node["enum"], "llama.cpp rejects empty enums before inference"
            for child in node.values():
                inspect(child)
        elif isinstance(node, list):
            for child in node:
                inspect(child)

    inspect(schema)
    finding = {
        "operation": "reconcile_evidence",
        "arguments": {
            "findings": [
                {
                    "subject": "research",
                    "criterion": "test",
                    "value": None,
                    "citations": ["unread-source"],
                }
            ]
        },
    }
    with pytest.raises(ReplayError):
        validate(finding, schema)
