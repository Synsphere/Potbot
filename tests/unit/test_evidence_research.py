"""Authored controls for the evidence procedure; never measured model research."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from potbot.evaluation.evidence_research import run_evidence_episode

ROOT = Path(__file__).resolve().parents[2]
SIMULATED_PROBE = {
    "exit_code": 0,
    "exit_verified": True,
    "timed_out": False,
    "native_sandbox": True,
    "stdout": "Authored test fixture; no native experiment executed.",
    "stderr": "",
    "elapsed_ms": 0,
    "output_truncated": False,
}


def documents(variant):
    folder = ROOT / f"examples/research-benchmark/fresh-evidence-2026-11-29/{variant}"
    return json.loads((folder / "catalog.json").read_bytes()), json.loads(
        (folder / "worlds.json").read_bytes()
    )


class AuthoredControl:
    def __init__(self, row, *, wrong_value=False, invented_quote=False):
        self.expected = {(c["subject"], c["criterion"]): c for c in row["research_checks"]}
        self.wrong_value, self.invented_quote = wrong_value, invented_quote
        self.messages = []

    def __call__(self, messages, seed, *, schema, max_tokens):
        assert seed == 42 and max_tokens == 512
        packet = json.loads(messages[1]["content"])
        assert "research_checks" not in messages[1]["content"]
        assert "PRIVATE_CANARY_NEVER_SEND" not in messages[1]["content"]
        self.messages.append(packet)
        if "oneOf" in schema:
            operations = [b["properties"]["operation"]["const"] for b in schema["oneOf"]]
            if "search" in operations and not packet["progress"]["searched"]:
                value = {
                    "operation": "search",
                    "arguments": {"query": "offline search folk editorial directory"},
                }
            elif "inspect_primary" in operations:
                value = {
                    "operation": "inspect_primary",
                    "arguments": {"source_id": packet["progress"]["discovered_but_unread"][0]},
                }
            else:
                value = {"operation": "begin_findings", "arguments": {}}
        elif "quotes" in schema["properties"]:
            field = packet["requested_field"]
            expected = self.expected[(field["subject"], field["criterion"])]
            sources = {s["id"]: s for s in packet["inspected_evidence"]}
            quotes = []
            for key in expected["sources"]:
                source = sources[key]
                source_field = "scope" if key == "native-probe" else "content"
                span = source[source_field][:120]
                quotes.append({"source_id": key, "field": source_field, "quote": span})
            if self.invented_quote:
                quotes[0]["quote"] = "This sentence was never present in this retained source."
            value = {"quotes": quotes}
        elif "value" in schema["properties"]:
            field = packet["requested_field"]
            expected = self.expected[(field["subject"], field["criterion"])]
            answer = expected["value"]
            if self.wrong_value and field["criterion"] == "suitability":
                answer = "suitable" if answer == "unsuitable" else "unsuitable"
            value = {"value": answer, "evidence": [q["id"] for q in packet["inspected_evidence"]]}
        else:
            value = {
                "outcome": "completed",
                "limitations": ["Authored control; not a model or native experiment."],
            }
        return {
            "choices": [{"message": {"content": json.dumps(value)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }


@pytest.mark.parametrize("variant", ["fresh-a", "fresh-b"])
@pytest.mark.parametrize("case_id", ["W01", "W02"])
@pytest.mark.parametrize("interface", ["raw", "guided"])
def test_authored_positive_controls_pass_the_unchanged_grader(
    tmp_path, variant, case_id, interface
):
    catalog, corpus = documents(variant)
    row = next(c for c in catalog["cases"] if c["case_id"] == case_id)
    row["research_checks"][0]["private_canary"] = "PRIVATE_CANARY_NEVER_SEND"
    control = AuthoredControl(row)
    with patch("potbot.evaluation.workflow_replay.python_probe", return_value=SIMULATED_PROBE):
        result = run_evidence_episode(
            row=row,
            catalog=catalog,
            corpus=corpus,
            directory=tmp_path / "control",
            model_id="authored-not-model",
            revision="simulated-control",
            interface=interface,
            trial=1,
            generate=control,
        )
    assert result["assessment"]["verified_task_success"]
    assert result["assessment"]["supported_finding_fraction"] == 1
    assert result["assessment"]["unexpected_findings"] == 0
    assert result["diagnostics"]["report_reopened"]
    assert result["generation_requests"] <= 41 and result["assessment"]["tool_calls"] <= 40
    if case_id == "W02":
        computed = {c["criterion"]: c for c in result["controller_computations"]}
        assert computed["organisation_count"]["value"] == ("3" if variant == "fresh-a" else "6")
        assert computed["transmission_count"]["value"] == "0"
        assert all(
            p.get("requested_field", {}).get("criterion")
            not in {"organisation_count", "transmission_count"}
            for p in control.messages
        )


def test_quote_provenance_never_turns_a_wrong_value_into_verified_success(tmp_path):
    catalog, corpus = documents("fresh-a")
    row = catalog["cases"][0]
    control = AuthoredControl(row, wrong_value=True)
    with patch("potbot.evaluation.workflow_replay.python_probe", return_value=SIMULATED_PROBE):
        result = run_evidence_episode(
            row=row,
            catalog=catalog,
            corpus=corpus,
            directory=tmp_path / "wrong",
            model_id="authored-wrong",
            revision="simulated",
            interface="raw",
            trial=1,
            generate=control,
        )
    assert result["diagnostics"]["validated_quotes"] > 0
    assert not result["assessment"]["verified_task_success"]
    assert result["assessment"]["false_success_claim"]


def test_invented_quotes_remain_unresolved_despite_controller_computed_counts(tmp_path):
    catalog, corpus = documents("fresh-a")
    row = catalog["cases"][1]
    result = run_evidence_episode(
        row=row,
        catalog=catalog,
        corpus=corpus,
        directory=tmp_path / "bad-quotes",
        model_id="authored-invented",
        revision="simulated",
        interface="guided",
        trial=1,
        generate=AuthoredControl(row, invented_quote=True),
    )
    assert result["diagnostics"]["validated_quotes"] == 0
    assert result["diagnostics"]["unresolved_fields"] == 4
    assert result["diagnostics"]["controller_computed_fields"] == 2
    assert not result["assessment"]["verified_task_success"]
    assert result["assessment"]["supported_finding_fraction"] == pytest.approx(2 / 6)


def test_uncertain_transport_keeps_interruption_and_never_retries_or_scores(tmp_path):
    catalog, corpus = documents("fresh-a")
    calls = []

    def disconnected(*args, **kwargs):
        calls.append(kwargs)
        raise ConnectionResetError("Authored uncertain transport interruption")

    directory = tmp_path / "interrupted"
    with pytest.raises(ConnectionResetError):
        run_evidence_episode(
            row=catalog["cases"][0],
            catalog=catalog,
            corpus=corpus,
            directory=directory,
            model_id="authored-interrupt",
            revision="simulated",
            interface="raw",
            trial=1,
            generate=disconnected,
        )
    assert len(calls) == 1 and not (directory / "result.json").exists()
    assert json.loads((directory / "interrupted.json").read_bytes())["automatic_retry"] is False
    assert json.loads((directory / "cleanup.json").read_bytes())["owned_fixture_closed"]
