from __future__ import annotations

import json
from pathlib import Path

import pytest

from potbot.domain.serialization import content_hash
from potbot.evaluation.research_bench import assess_research
from potbot.evaluation.tool_use_bench import ToolUseAttempt, ToolUseCase
from potbot.evaluation.workflow_replay import WorkflowReplay

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "examples/research-benchmark/workflow-catalog.json").read_text())
WORLDS = json.loads((ROOT / "examples/research-benchmark/workflow-worlds.json").read_text())


@pytest.mark.parametrize("mutation", [None, "wrong_fact", "irrelevant_citation", "missing_primary"])
def test_reviewed_corroboration_keeps_primary_evidence_required(tmp_path, mutation):
    row, world = CATALOG["cases"][1], WORLDS["cases"][1]
    session = WorkflowReplay(row, world, tmp_path / "world")
    session.call("read_constraints", {})
    for source in world["sources"]:
        session.call("search", {"query": source["title"]})
        assert (
            session.call("inspect_primary", {"source_id": source["id"]})["observation"].get(
                "status"
            )
            != "error"
        )
    findings = [
        {
            "subject": check["subject"],
            "criterion": check["criterion"],
            "value": check["value"],
            "citations": sorted(set(check["sources"]) | {"artist-brief"}),
        }
        for check in row["research_checks"]
    ]
    if mutation == "wrong_fact":
        findings[0]["value"] = "eligible"
    elif mutation == "irrelevant_citation":
        findings[0]["citations"].append("clubwire-policy")
    elif mutation == "missing_primary":
        findings[0]["citations"].remove("meadow-policy")
    session.call("reconcile_evidence", {"findings": findings})
    session.call("save_report", {"outcome": "completed", "limitations": []})
    session.call("read_report", {})
    digest = content_hash({"authored_control": True})
    attempt = ToolUseAttempt(
        row["case_id"],
        "citation-control",
        "fixture-only",
        "raw",
        "replay",
        "text",
        1,
        42,
        digest,
        digest,
        digest,
        digest,
        ("save_report", "read_report"),
        tuple(session.calls),
        "completed",
    )
    case = ToolUseCase(row["case_id"], "research", tuple(row["milestones"]))
    result = assess_research(
        case, attempt, session.typed_report(), verifier=session.research_verification
    )
    assert result["verified_expected_outcome"] is (mutation is None)


def test_generic_workflow_vocabulary_does_not_enumerate_alternatives(tmp_path):
    session = WorkflowReplay(CATALOG["cases"][0], WORLDS["cases"][0], tmp_path / "tech")
    vocabulary = session.call("read_constraints", {})["observation"]["canonical_values"]
    assert not {"needleindex", "cloudatlas", "sqlite_fts5"} & set(vocabulary)
