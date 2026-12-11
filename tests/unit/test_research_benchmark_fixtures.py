import importlib.util
import json
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.evaluation.balanced_choices import choice_position_audit
from potbot.evaluation.research_fixture import research_reference, run_research_smoke

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "examples/research-benchmark"
CATALOG = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
CORPUS = json.loads((DATA / "replay-corpus.json").read_text(encoding="utf-8"))


def test_all_development_references_pass_and_false_claim_mutants_fail():
    result = run_research_smoke(CATALOG, CORPUS)
    assert result["passed"] is True
    assert len(result["cases"]) == 16
    assert sum(row["expected_outcome"] == "blocked" for row in result["cases"]) == 2
    assert result["live_models_run"] == result["search_provider_calls"] == 0
    assert result["model_performance_measured"] is False
    assert result["model_qualified"] is False


@pytest.mark.parametrize("case_id", [row["case_id"] for row in CATALOG["cases"]])
def test_every_finding_refers_to_an_actual_retained_fixture_observation(case_id):
    _, attempt, report, checks = research_reference(CATALOG, CORPUS, case_id)
    observed = {call.observation_sha256 for call in attempt.calls}
    assert all(set(row.evidence_sha256) <= observed for row in report.findings)
    assert all(row.required_evidence_sha256 for row in checks)


def test_decisions_load_in_existing_runner_and_do_not_pretend_to_execute():
    suite = RoleSuite.from_dict(
        json.loads((DATA / "planning-suite.json").read_text(encoding="utf-8"))
    )
    assert len(suite.cases) == 48
    audit = choice_position_audit(json.loads((DATA / "planning-suite.json").read_text()))
    assert audit["independent_cases"] == 16
    assert audit["gold_position_counts"] == {0: 16, 1: 16, 2: 16}
    assert audit["every_case_covers_each_position"] is True
    assert {case.split for case in suite.cases} == {"development"}
    assert {case.role for case in suite.cases} == {"tool_selection"}
    assert all("not research execution" in case.task for case in suite.cases)


def test_existing_catalogue_cli_exports_task_without_oracle_or_source_setup():
    spec = importlib.util.spec_from_file_location(
        "research_catalog_cli", ROOT / "scripts/benchmark_tool_use.py"
    )
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    catalog = cli.load_catalog(DATA / "catalog.json")
    for case in catalog["cases"]:
        exported = cli.model_task(catalog, case["case_id"])
        assert set(exported) == {
            "schema",
            "suite_sha256",
            "case_id",
            "task",
            "constraints",
            "limits",
        }
        assert "research_checks" not in exported
        assert "fixture_setup" not in exported


def test_missing_source_bundle_or_duplicate_case_cannot_pass_smoke():
    for bad in (
        {**CORPUS, "cases": CORPUS["cases"][:-1]},
        {**CORPUS, "cases": [*CORPUS["cases"], CORPUS["cases"][0]]},
    ):
        with pytest.raises(InvalidInputError):
            run_research_smoke(CATALOG, bad)
