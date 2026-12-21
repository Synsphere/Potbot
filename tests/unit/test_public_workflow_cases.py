"""Test built-in public corpus preparation through the real benchmark entry point."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoleSuite, prompt_for_case, rubric_score
from potbot.evaluation.public_workflow_cases import (
    CATEGORY_ROLES,
    COUNTS,
    SOURCE_CASES_SHA256,
    build_cases,
    prepare_public_workflow_suite,
)

CLI = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_agentic_models.py"


def test_reviewed_corpus_digest_and_preserved_cases() -> None:
    source = build_cases()
    suite = prepare_public_workflow_suite()
    assert content_hash(source) == SOURCE_CASES_SHA256
    assert suite.identity == prepare_public_workflow_suite().identity
    assert Counter(x["category"] for x in source) == COUNTS
    assert len(suite.cases) == len({case.task for case in suite.cases}) == 157
    for original, case in zip(source, suite.cases, strict=True):
        assert case.id == original["id"]
        assert case.task == original["prompt"]
        assert case.expected == original["expected"]
        assert case.split == "development"
        assert rubric_score(case, json.dumps(case.expected)) == 1
        assert case.role == CATEGORY_ROLES[original["category"]]
        assert case.context == {"synthetic_category": original["category"]}
        prompt = prompt_for_case("qwen3:0.6b", case, "generic")
        changed = prompt_for_case(
            "qwen3:0.6b", replace(case, expected={"answer": "unpublished-score-marker"}), "generic"
        )
        assert prompt == changed
        assert "unpublished-score-marker" not in prompt.user


@pytest.mark.parametrize(
    "output",
    [
        '{"answer": true}',
        '{"answer": 1.0}',
        '{"answer": 4}',
        '{"answer": 1, "explanation": "extra"}',
        '{"answer": 1, "answer": 1}',
        '{"answer": NaN}',
        'the answer is {"answer": 1}',
        '\x60\x60\x60json\n{"answer":1}\n\x60\x60\x60',
    ],
)
def test_exact_defenses(output: str) -> None:
    case = replace(prepare_public_workflow_suite().cases[0], expected={"answer": 1})
    assert rubric_score(case, '{ "answer": 1 }') == 1
    assert rubric_score(case, output) == 0


def test_cli_export_readback_preflight_and_collision(tmp_path: Path) -> None:
    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    out = tmp_path / "offline.json"
    result = invoke("prepare-public-workflow-suite", "--output", str(out))
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt["network_started"] is False
    assert receipt["qualified"] is False
    assert receipt["source_cases_sha256"] == SOURCE_CASES_SHA256
    original = out.read_bytes()
    suite = RoleSuite.from_dict(json.loads(original))
    assert suite.identity == receipt["suite_sha256"]
    assert len(suite.cases) == 157

    second = invoke("prepare-public-workflow-suite", "--output", str(out))
    assert second.returncode == 2
    assert out.read_bytes() == original

    models = tmp_path / "deterministic-models.json"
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
                        "roles": list(CATEGORY_ROLES.values()),
                        "revision": "unit-test",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    preflight = invoke(
        "preflight", "--suite", str(out), "--models", str(models), "--variants", "generic"
    )
    assert preflight.returncode == 0, preflight.stderr
    matrix = json.loads(preflight.stdout)
    assert matrix["network_started"] is False
    assert matrix["qualified"] is False
    assert matrix["matrix_attempts"] == 157
    assert matrix["possible_local_calls"] == 157
