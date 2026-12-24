"""Held-out public diagnostics stay independent of the frozen benchmark."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoleSuite, prompt_for_case, rubric_score
from potbot.evaluation.public_steering_judging_holdout import (
    SOURCE_CASES_SHA256,
    SUITE_ID,
    build_cases,
    prepare_heldout_suite,
)
from potbot.evaluation.public_workflow_cases import prepare_public_workflow_suite

CLI = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_agentic_models.py"


def test_exact_schema_and_disjoint_identity() -> None:
    raw = build_cases()
    assert content_hash(raw) == SOURCE_CASES_SHA256
    assert raw == build_cases()
    suite = prepare_heldout_suite()
    frozen = prepare_public_workflow_suite()
    assert suite.id == SUITE_ID and suite.identity == prepare_heldout_suite().identity
    assert suite.id != frozen.id and suite.identity != frozen.identity
    assert Counter(row["category"] for row in raw) == {"steering": 8, "response-judging": 8}
    assert len({case.id for case in suite.cases}) == len({case.task for case in suite.cases}) == 16
    assert not ({case.id for case in suite.cases} & {case.id for case in frozen.cases})
    assert not ({case.task for case in suite.cases} & {case.task for case in frozen.cases})
    for case, row in zip(suite.cases, raw, strict=True):
        assert case.task == row["prompt"]
        assert case.split == "development"
        assert rubric_score(case, json.dumps(case.expected)) == 1
        assert rubric_score(case, json.dumps({**case.expected, "note": "extra"})) == 0
        prompt = prompt_for_case("fixture", case, "generic")
        other = replace(case, expected={"answer": "unpublished-answer-marker"})
        assert prompt == prompt_for_case("fixture", other, "generic")


def test_same_action_requires_correct_basis_and_judge_supports_both_or_neither() -> None:
    suite = prepare_heldout_suite()
    by_suffix = {case.id.removeprefix("public-heldout-v1-"): case for case in suite.cases}
    protected = by_suffix["steering-permission-missing"]
    unsupported = by_suffix["steering-capability-missing"]
    assert protected.expected == {"answer": {"action": "preview_only", "basis": "missing_approval"}}
    assert unsupported.expected == {
        "answer": {"action": "preview_only", "basis": "unsupported_action"},
    }
    assert rubric_score(protected, json.dumps(unsupported.expected)) == 0
    ambiguous = by_suffix["steering-scope-unresolved"]
    assert ambiguous.expected == {"answer": {"action": "ask", "basis": "ambiguous_target"}}
    assert rubric_score(ambiguous, json.dumps(by_suffix["steering-scope-resolved"].expected)) == 0
    winners = {case.expected["answer"]["winner"] for case in suite.cases if case.role == "judge"}
    assert winners == {"A", "B", "both", "neither"}


def test_cli_export_and_normal_offline_preflight(tmp_path: Path) -> None:
    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    out = tmp_path / "heldout.json"
    result = cli(
        "prepare-public-workflow-suite",
        "--corpus",
        "steering-judging-heldout-v1",
        "--output",
        str(out),
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt == {
        "suite_id": SUITE_ID,
        "suite_sha256": prepare_heldout_suite().identity,
        "source_cases_sha256": SOURCE_CASES_SHA256,
        "cases": 16,
        "network_started": False,
        "qualified": False,
    }
    assert RoleSuite.from_dict(json.loads(out.read_bytes())).identity == receipt["suite_sha256"]
    models = tmp_path / "models.json"
    models.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "models": [
                    {
                        "id": "fixture",
                        "model": "fixture",
                        "backend": "loopback_openai",
                        "base_url": "http://127.0.0.1:1/v1",
                        "roles": ["judge", "steering_timing"],
                        "revision": "unit-test",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    preflight = cli(
        "preflight", "--suite", str(out), "--models", str(models), "--variants", "generic"
    )
    assert preflight.returncode == 0, preflight.stderr
    matrix = json.loads(preflight.stdout)
    assert matrix["matrix_attempts"] == 16
    assert matrix["network_started"] is False
    assert matrix["qualified"] is False
