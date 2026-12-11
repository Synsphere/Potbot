import importlib.util
import json
import os
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.tool_use_fixture import run_repository_tool_smoke

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "tool_use_cli", ROOT / "scripts/benchmark_tool_use.py"
)
assert SPEC and SPEC.loader
CLI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLI)


def test_catalog_covers_requested_platforms_and_repository_mutation():
    catalog = CLI.load_catalog(ROOT / "examples/tool-use-benchmark/catalog.json")
    assert {row["platform"] for row in catalog["cases"]} >= {"youtube", "tiktok", "gsc", "github"}
    assert any("apply_patch" in row["milestones"] for row in catalog["cases"])
    assert len(catalog["source_workflow"]["profiles"]) == 3


def test_export_does_not_leak_fixture_setup_or_expected_milestones():
    catalog = CLI.load_catalog(ROOT / "examples/tool-use-benchmark/catalog.json")
    exported = CLI.model_task(catalog, "R03")
    assert set(exported) == {"schema", "suite_sha256", "case_id", "task", "constraints", "limits"}
    assert "verification_checks" not in exported
    assert "milestones" not in exported


def test_public_case_cannot_be_relabeled_as_secret_holdout(tmp_path):
    catalog = CLI.load_catalog(ROOT / "examples/tool-use-benchmark/catalog.json")
    catalog["cases"][0]["split"] = "holdout"
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    with pytest.raises(InvalidInputError):
        CLI.load_catalog(path)


@pytest.mark.skipif(os.name != "posix", reason="existing Git fixture needs native POSIX cleanup")
def test_real_git_patch_and_independent_behavioral_oracle():
    result = run_repository_tool_smoke(ROOT / ".potbot/tool-use/smoke-tests")
    assert result["passed"] is True
    assert result["oracle"]["baseline_failed"] is True
    assert result["oracle"]["behavioral_exit"] == 0
    assert result["unmodified_false_claim"]["false_success_claim"] is True
    assert result["scoped_patch"]["verified_task_success"] is True
    assert result["stale_patch_rejected"] is True
    assert result["fixture_child_removed"] is True
    assert result["caller_sentinel_preserved_after_cleanup"] is True
    assert result["live_models_run"] == 0
    assert result["github_connector_executed"] is False
    assert result["model_qualified"] is False
