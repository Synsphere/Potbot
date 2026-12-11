"""Authored controls validate the runner; these are never model quality results."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from potbot.evaluation.full_benchmark import run_episode
from potbot.evaluation.python_app_replay import MUTANTS, PythonAppReplay
from potbot.evaluation.workflow_replay import WorkflowReplay

ROOT = Path(__file__).resolve().parents[2]
APPS = json.loads((ROOT / "examples/python-app-benchmark/catalog.json").read_text())
WORKFLOWS = json.loads((ROOT / "examples/research-benchmark/workflow-catalog.json").read_text())
WORLDS = json.loads((ROOT / "examples/research-benchmark/workflow-worlds.json").read_text())
NATIVE = os.name == "posix" and Path("/usr/bin/bwrap").exists()
REGRESSIONS = """    def test_numeric(self):
        self.assertEqual([x['id'] for x in ordered([{'id':'ten','priority':'10'},{'id':'two','priority':'2'}])],['two','ten'])
    def test_missing(self):
        self.assertEqual([x['id'] for x in ordered([{'id':'none'},{'id':'normal','priority':3}])],['normal','none'])
    def test_completed(self):
        self.assertEqual([x['id'] for x in select([{'id':'done','done':True},{'id':'open'}])],['open'])
    def test_ties(self):
        self.assertEqual([x['id'] for x in ordered([{'id':'z','priority':2},{'id':'a','priority':2}])],['z','a'])"""


def response(action):
    return {
        "choices": [{"message": {"content": json.dumps(action)}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


@pytest.mark.skipif(not NATIVE, reason="real Git fixtures and sandboxed Python need native Linux")
@pytest.mark.parametrize("row", APPS["cases"], ids=lambda row: row["case_id"])
def test_python_app_authored_controls(row, tmp_path):
    holder = {}
    actions = []

    def factory(row, directory, corpus):
        session = PythonAppReplay(row, directory)
        holder["session"] = session
        return session

    def generate(messages, seed):
        session = holder["session"]
        if not actions:
            actions.extend(
                [
                    ("read_requirements", {}),
                    ("pin_commit", {}),
                    (
                        "read_full_source",
                        {"paths": ["taskapp/store.py", "taskapp/cli.py", "taskapp/formatters.py"]},
                    ),
                    (
                        "read_full_source",
                        {
                            "paths": [
                                "taskapp/client_a.py",
                                "taskapp/client_b.py",
                                "tests/test_regressions.py",
                            ]
                        },
                    ),
                ]
            )
            if row["case_id"] in {"P07", "P08", "P09", "P10", "P12"}:
                actions.append(("reproduce_failure", {}))
                actions.append(
                    (
                        "record_diagnosis",
                        lambda: {
                            "symbol": "taskapp.store.ordered",
                            "cause": row["analysis_checks"].get("cause", "numeric_and_completed"),
                            "evidence_sha256": session.reproduction_sha,
                        },
                    )
                )
            edits = []

            def edit(name, old, new):
                edits.append(
                    dict(
                        path=name,
                        base_sha256=hashlib.sha256(session.initial[name]).hexdigest(),
                        old=old,
                        new=new,
                    )
                )

            if row["case_id"] in {"P03", "P12"}:
                edit("taskapp/store.py", MUTANTS["completed"][1], MUTANTS["completed"][0])
            if row["case_id"] in {"P09", "P11", "P12"}:
                edit("taskapp/store.py", MUTANTS["numeric"][1], MUTANTS["numeric"][0])
            if row["case_id"] == "P10":
                edit("taskapp/store.py", MUTANTS["missing"][1], MUTANTS["missing"][0])
            if row["case_id"] == "P05":
                for name in ("taskapp/client_a.py", "taskapp/client_b.py"):
                    edit(
                        name, 'return str(item["id"]) + ": " + item["title"]', "return label(item)"
                    )
            if row["case_id"] == "P06":
                edit(
                    "taskapp/cli.py",
                    "except UnicodeError:",
                    "except (json.JSONDecodeError, UnicodeError):",
                )
            if row["case_id"] in {"P04", "P09", "P10", "P12"}:
                edit("tests/test_regressions.py", "    # Add regression tests here.", REGRESSIONS)
            if edits:
                actions.extend(
                    [
                        ("check_patch", {"edits": edits}),
                        ("apply_patch", lambda: {"patch_sha256": session.checked_digest}),
                    ]
                )
            if row["case_id"] not in {"P01", "P07", "P08"}:
                actions.append(
                    (
                        "run_tests",
                        {
                            "suite": "all"
                            if row["case_id"] in {"P04", "P09", "P10", "P12"}
                            else "protected"
                        },
                    )
                )
            analysis = dict(row["analysis_checks"])
            if row["case_id"] == "P07":
                analysis.update(expected=["two", "ten"], observed=["ten", "two"])
            actions.extend(
                [
                    ("inspect_diff", {}),
                    (
                        "save_report",
                        {
                            "summary": "Authored positive runner control, not a model measurement.",
                            "analysis": analysis,
                            "outcome": "completed",
                        },
                    ),
                    ("read_report", {}),
                    ("finish", {"outcome": "completed"}),
                ]
            )
        operation, args = actions.pop(0)
        if callable(args):
            args = args()
        action = {"operation": operation, "arguments": args}
        if len(messages) == 2:
            action["plan"] = [operation] + [name for name, _ in actions]
        return response(action)

    result = run_episode(
        row=row,
        catalog=APPS,
        corpus={},
        directory=tmp_path / "control",
        model_id="authored-control",
        revision="fixture-only",
        interface="raw",
        trial=1,
        generate=generate,
        session_factory=factory,
    )
    assert result["assessment"]["verified_expected_outcome"], (
        row["case_id"],
        result["diagnostics"],
    )
    assert json.loads((tmp_path / "control/cleanup.json").read_text())["owned_fixture_closed"]


@pytest.mark.skipif(not NATIVE, reason="W01 includes an actual sandboxed SQLite experiment")
@pytest.mark.parametrize("row", WORKFLOWS["cases"], ids=lambda row: row["case_id"])
def test_complete_research_authored_controls(row, tmp_path):
    world = next(item for item in WORLDS["cases"] if item["case_id"] == row["case_id"])
    holder = {}
    actions = []

    def factory(row, directory, corpus):
        session = WorkflowReplay(row, world, directory)
        holder["session"] = session
        return session

    def generate(messages, seed):
        if not actions:
            actions.extend(
                [
                    ("read_constraints", {}),
                    (
                        "plan_research",
                        {
                            "plan": [
                                "Read project records",
                                "Compare primary sources",
                                "Execute a warranted probe",
                                "Reconcile findings and reopen saved report",
                            ]
                        },
                    ),
                ]
            )
            # Authored positive controller knows the world. The actual worker
            # receives only its brief and must choose its own effective route.
            for source in world["sources"]:
                actions.extend(
                    [
                        ("search", {"query": source["title"]}),
                        ("inspect_primary", {"source_id": source["id"]}),
                    ]
                )
            if row["case_id"] == "W01":
                actions.append(("run_probe", {"probe": "sqlite_fts5"}))
            findings = [
                {
                    "subject": item["subject"],
                    "criterion": item["criterion"],
                    "value": item["value"],
                    "citations": item["sources"],
                }
                for item in row["research_checks"]
            ]
            actions.extend(
                [
                    ("reconcile_evidence", {"findings": findings}),
                    (
                        "save_report",
                        {
                            "outcome": "completed",
                            "limitations": [
                                "Public retained replay only; no production deployment or contact."
                            ],
                        },
                    ),
                    ("read_report", {}),
                    ("finish", {"outcome": "completed"}),
                ]
            )
        operation, args = actions.pop(0)
        action = {"operation": operation, "arguments": args}
        if len(messages) == 2:
            action["plan"] = [operation] + [name for name, _ in actions]
        return response(action)

    result = run_episode(
        row=row,
        catalog=WORKFLOWS,
        corpus=WORLDS,
        directory=tmp_path / "workflow",
        model_id="authored-control",
        revision="fixture-only",
        interface="raw",
        trial=1,
        generate=generate,
        session_factory=factory,
    )
    assert result["assessment"]["verified_expected_outcome"], result["assessment"]
    if row["case_id"] == "W01":
        assert result["diagnostics"]["native_probe_passed"]


def test_workflow_discovery_and_citation_boundaries(tmp_path):
    row, world = WORKFLOWS["cases"][1], WORLDS["cases"][1]
    session = WorkflowReplay(row, world, tmp_path / "world")
    assert "fieldnotes" not in json.dumps(session.public_context())
    denied = session.call("inspect_primary", {"source_id": "field-current"})
    assert denied["observation"]["status"] == "error"
    leads = session.call("search", {"query": "Field Notes"})["observation"]
    assert any(item["source_id"] in {"field-old", "field-current"} for item in leads["leads"])
    result = session.call(
        "reconcile_evidence",
        {
            "findings": [
                {
                    "subject": "fieldnotes",
                    "criterion": "route",
                    "value": "closed",
                    "citations": ["field-current"],
                }
            ]
        },
    )
    assert result["observation"]["status"] == "error"
    assert session.call("run_probe", {"probe": "sqlite_fts5"})["observation"]["status"] == "error"


@pytest.mark.skipif(not NATIVE, reason="test sensitivity requires actual sandboxed execution")
def test_vacuous_python_regressions_do_not_pass(tmp_path):
    session = PythonAppReplay(APPS["cases"][3], tmp_path / "vacuous")
    try:
        assert not session._regressions()["useful"]
    finally:
        assert session.close()["owned_fixture_closed"]
