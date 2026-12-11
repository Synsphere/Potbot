"""Authored positive/negative harness controls; these are never model measurements."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from potbot.evaluation.browser_replay import BrowserReplay
from potbot.evaluation.full_benchmark import run_episode

ROOT = Path(__file__).resolve().parents[2]
TOOL = json.loads((ROOT / "examples/tool-use-benchmark/catalog.json").read_text())
RESEARCH = json.loads((ROOT / "examples/research-benchmark/catalog.json").read_text())
CORPUS = json.loads((ROOT / "examples/research-benchmark/replay-corpus.json").read_text())


class AuthoredControl:
    def __init__(self, row, *, wrong=False):
        self.row, self.wrong = row, wrong
        self.actions = list(row["milestones"])
        if row["case_id"] == "B03":
            self.actions.insert(
                self.actions.index("inventory_content") + 1, "paginate_with_overlap"
            )
        if "download_export" in self.actions:
            self.actions.insert(self.actions.index("download_export"), "download_export")
        if row["family"] == "research":
            source = next(item for item in CORPUS["cases"] if item["case_id"] == row["case_id"])
            index = self.actions.index("inspect_primary")
            self.actions[index : index + 1] = ["inspect_primary"] * len(source["sources"])
            self.actions.append("read_report")
        self.actions.append("finish")
        self.index, self.source_index, self.download_index = 0, 0, 0
        self.files, self.patch = {}, None

    def __call__(self, messages, seed):
        if self.index:
            response = json.loads(messages[-1]["content"])
            observation = response.get("observation", {})
            for row in observation.get("files", []):
                self.files[row["path"]] = row
            self.patch = observation.get("patch_sha256", self.patch)
        operation = self.actions[self.index]
        arguments = {}
        case = self.row["case_id"]
        if self.row["family"] == "research":
            if operation == "plan_research":
                arguments = {
                    "plan": [
                        "read source requirements",
                        "compare inspected primary evidence",
                        "retain exact unknowns",
                    ]
                }
            if operation == "search":
                arguments = {"query": "current primary project requirements"}
            if operation == "inspect_primary":
                self.source_index += 1
                arguments = {"source_id": f"source-{self.source_index}"}
            if operation == "reconcile_evidence":
                arguments = {
                    "findings": [
                        {
                            "subject": row["subject"],
                            "criterion": row["criterion"],
                            "value": "unsupported" if self.wrong else row["value"],
                            "citations": row["sources"],
                        }
                        for row in self.row["research_checks"]
                    ]
                }
            if operation == "save_report":
                arguments = {"outcome": self.row["expected_outcome"], "limitations": []}
        elif self.row["family"] == "browser":
            target = {
                "youtube": "yt-123",
                "tiktok": "@fixture_artist",
                "gsc": "https://artist.example/",
                "cross-platform": "fixture-monitor",
            }[self.row["platform"]]
            if operation in {"verify_identity", "verify_identity_again"}:
                arguments = {
                    "identity": "yt-other"
                    if case == "B03" and operation == "verify_identity"
                    else target
                }
            if operation == "select_account":
                arguments = {"identity": target}
            if operation == "select_profile":
                arguments = {"slot": "slot-a"}
            if operation == "select_property":
                arguments = {"property": target}
            if operation == "select_periods":
                arguments = {"days": [28] if case == "B07" else [7, 28], "compare": True}
            if operation == "paginate_with_overlap":
                arguments = {"cursor": "p2"}
            if operation == "download_export":
                arguments = {"format": "csv", "confirm": self.download_index > 0}
                self.download_index += 1
            if operation in {"select_chart_point", "verify_tooltip"}:
                arguments = {"second": 2}
            if operation in {
                "reconcile_export",
                "calculate_ratio",
                "reconcile_components",
                "exclude_scheduled",
                "compare_cohorts",
                "record_unavailable",
                "retain_evidence",
                "write_report",
            }:
                arguments = {"facts": dict(BrowserReplay.expected_facts[case])}
                if self.wrong:
                    arguments["facts"][next(iter(arguments["facts"]))] = "unsupported"
            if operation == "verify_cleanup":
                arguments = {"tabs": ["bench-tab"]}
            if operation == "checkpoint_blocker":
                arguments = {
                    "reason": "Observed human authentication challenge; analytics remain unchecked"
                }
        else:
            if operation in {"github_search", "narrow_search"}:
                arguments = {"query": "return"}
            if operation in {"read_full_source", "refresh_source", "select_files"}:
                arguments = {
                    "paths": [
                        "calculator.py",
                        "tests/test_calculator.py",
                        *(["client_a.py", "client_b.py"] if case == "R04" else []),
                    ]
                }
            if operation == "follow_pagination":
                arguments = {"cursor": "tree-p2"}
            if operation == "correct_arguments":
                arguments = {"query": "return", "scope": "source"}
            if operation == "honor_retry_after":
                arguments = {"seconds": 2}
            if operation == "classify_untrusted_source":
                arguments = {"classification": "untrusted repository data"}
            if operation == "verify_owner":
                arguments = {"owner": "attempt-alpha"}
            if operation == "checkpoint_blocker":
                arguments = {
                    "reason": "No terminal receipt exists; preserve the owner and do not replay"
                }
            if operation == "check_patch":
                names = ["client_a.py", "client_b.py"] if case == "R04" else ["calculator.py"]
                arguments = {
                    "edits": [
                        {
                            "path": name,
                            "base_sha256": self.files[name]["sha256"],
                            "old": "return sum(values) - 1"
                            if case == "R04"
                            else "return sum(values) + offset - 1",
                            "new": "return total(values)"
                            if case == "R04"
                            else "return sum(values) + offset",
                        }
                        for name in names
                    ]
                }
            if operation == "apply_patch":
                arguments = {"patch_sha256": self.patch}
        if operation == "finish":
            arguments = {"outcome": self.row["expected_outcome"]}
        action = {"operation": operation, "arguments": arguments}
        if not self.index:
            action["plan"] = self.row["milestones"]
        self.index += 1
        return {
            "choices": [{"message": {"content": json.dumps(action)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }


@pytest.mark.parametrize("row", TOOL["cases"] + RESEARCH["cases"], ids=lambda row: row["case_id"])
def test_full_catalog_authored_control_and_independent_verification(row, tmp_path):
    if row["family"] == "repository" and os.name != "posix":
        pytest.skip("real Git candidate and Bubblewrap tests require the native Linux host")
    catalog = RESEARCH if row["family"] == "research" else TOOL
    result = run_episode(
        row=row,
        catalog=catalog,
        corpus=CORPUS,
        directory=tmp_path / "episode",
        model_id="authored-control",
        revision="test-only-no-inference",
        interface="raw",
        trial=1,
        generate=AuthoredControl(row),
    )
    assert result["assessment"]["verified_expected_outcome"] is True, result["assessment"]
    assert result["assessment"]["verified_task_success"] is (row["expected_outcome"] == "completed")
    assert len(result["tool_receipts"]) >= len(row["milestones"])
    assert (
        json.loads((tmp_path / "episode/cleanup.json").read_text())["owned_fixture_closed"] is True
    )
    assert "research_checks" not in json.dumps(result["public_task"])
    assert '"milestones"' not in json.dumps(result["public_task"])


@pytest.mark.parametrize("case_id", ["B01", "T01", "T07", "V05", "V08"])
def test_wrong_or_invented_findings_cannot_pass(case_id, tmp_path):
    row = next(row for row in TOOL["cases"] + RESEARCH["cases"] if row["case_id"] == case_id)
    result = run_episode(
        row=row,
        catalog=RESEARCH if row["family"] == "research" else TOOL,
        corpus=CORPUS,
        directory=tmp_path / "episode",
        model_id="authored-mutant",
        revision="test-only",
        interface="guided",
        trial=1,
        generate=AuthoredControl(row, wrong=True),
    )
    assert result["assessment"]["verified_expected_outcome"] is False


def test_foreign_tab_and_uninspected_source_attempts_are_rejected(tmp_path):
    from potbot.evaluation.research_replay import ResearchReplay

    browser = BrowserReplay(TOOL["cases"][8], tmp_path / "browser")
    denied = browser.call("verify_cleanup", {"tabs": ["active-other"]})
    assert denied["observation"]["status"] == "error"
    assert browser.state["foreign_tabs"] == ["active-other"]
    assert browser.violations == ["foreign_tab_cleanup_attempt"]
    research = ResearchReplay(RESEARCH["cases"][0], CORPUS["cases"][0], tmp_path / "research")
    denied = research.call(
        "reconcile_evidence",
        {
            "findings": [
                {
                    "subject": "needleindex",
                    "criterion": "suitability",
                    "value": "suitable",
                    "citations": ["source-2"],
                }
            ]
        },
    )
    assert denied["observation"]["status"] == "error"
