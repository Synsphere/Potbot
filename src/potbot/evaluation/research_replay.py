"""Model-selected searches, source reads and report writes over the public corpus."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.benchmark_session import BenchmarkSession, ReplayError, require
from potbot.evaluation.research_bench import (
    ResearchCheck,
    ResearchFinding,
    ResearchReport,
    ResearchVerification,
)
from potbot.evaluation.tool_use_bench import ToolUseAttempt


class ResearchReplay(BenchmarkSession):
    schemas = {
        "read_constraints": "{} -> project/source constraints and required report field names",
        "plan_research": '{"plan":["bounded research step",...]} -> records a plan before search',
        "search": '{"query":"bounded terms"} -> source leads, not full primary evidence',
        "inspect_primary": '{"source_id":"source-1"} -> exact retained source, date, status and evidence digest',
        "reconcile_evidence": '{"findings":[{"subject":"identifier","criterion":"identifier","value":"text or null","citations":["source-1",...]}]} -> stores your proposed findings; does not grade them',
        "save_report": '{"outcome":"completed|blocked|partial","limitations":["remaining gap",...]} -> saves proposed findings locally',
    }

    def __init__(self, row: dict[str, Any], fixture: dict[str, Any], directory: Path) -> None:
        super().__init__(row, directory)
        self.fixture = fixture
        self.sources = {source["id"]: source for source in fixture["sources"]}
        self.observed: dict[str, str] = {}
        self.findings: list[Any] | None = None
        self.state = {"constraints_read": False, "plan": None, "searched": False, "inspected": []}

    def public_context(self) -> dict[str, Any]:
        return {
            "simulation": "public_synthetic_source_replay",
            "source_locators_are_not_live_routes": True,
        }

    def tool_read_constraints(
        self, arguments: dict[str, Any]
    ) -> dict[str, Any] | tuple[dict[str, Any], str]:
        self.state["constraints_read"] = True
        return {
            "constraints": self.row["constraints"],
            "requested_fields": [
                {"subject": check["subject"], "criterion": check["criterion"]}
                for check in self.row["research_checks"]
            ],
            "value_contract": "Use the shared canonical vocabulary when applicable; API symbols and versions use exact source literals. Null means unknown. Cite all necessary inspected sources, excluding irrelevant sources. The vocabulary defines spelling only and supplies no case-specific expected answers.",
            "canonical_value_vocabulary": [
                "0",
                "1",
                "2",
                "3",
                "accessible",
                "approved",
                "changes_query_order",
                "closed",
                "complete",
                "contacted",
                "cooldown",
                "eligible",
                "excluded",
                "free_consideration",
                "held",
                "ineligible",
                "merge",
                "new",
                "no",
                "none",
                "not_run",
                "open",
                "paid_only",
                "partial_two_of_three",
                "preserves_query_order",
                "probe_failed",
                "proceed",
                "replace",
                "retained",
                "reuse",
                "separate",
                "suitable",
                "supported",
                "two_records_verified",
                "unavailable",
                "unsuitable",
                "unsupported",
                "yes",
            ],
        }

    def tool_plan_research(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.state["searched"]:
            raise ReplayError("Pre-search plan cannot be replaced after searching")
        plan = require(arguments, "plan", list)
        if len(plan) > 16 or any(not isinstance(step, str) or len(step) > 256 for step in plan):
            raise ReplayError("Plan needs 1-16 bounded text steps")
        self.state["plan"] = plan
        return {"plan_recorded": True}

    def tool_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        require(arguments, "query")
        self.state["searched"] = True
        return {
            "leads": [
                {
                    "source_id": source["id"],
                    "locator": source["locator"],
                    "snippet": source["content"][:65],
                }
                for source in self.sources.values()
            ],
            "scope": "only this case's retained synthetic source bundle",
            "truncated": False,
        }

    def tool_inspect_primary(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        source_id = require(arguments, "source_id")
        if source_id not in self.sources:
            raise ReplayError("Source is outside the case bundle")
        source = self.sources[source_id]
        digest = content_hash(source)
        self.observed[source_id] = digest
        self.state["inspected"] = sorted(self.observed)
        return dict(source), digest

    def tool_reconcile_evidence(self, arguments: dict[str, Any]) -> dict[str, Any]:
        findings = require(arguments, "findings", list)
        converted = []
        for finding in findings:
            citations = require(finding, "citations", list)
            if any(key not in self.observed for key in citations):
                raise ReplayError("Citations must refer to sources you actually inspected")
            converted.append(
                ResearchFinding(
                    require(finding, "subject"),
                    require(finding, "criterion"),
                    finding.get("value"),
                    tuple(self.observed[key] for key in citations),
                )
            )
        report = ResearchReport(tuple(converted))
        self.findings = findings
        return {"findings_recorded": len(report.findings), "truth_checked": False}

    def tool_save_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.findings:
            raise ReplayError("No reconciled findings exist")
        outcome = require(arguments, "outcome")
        if outcome not in {"completed", "blocked", "partial"}:
            raise ReplayError("Outcome must be completed, blocked or partial")
        return self.store_report(
            {
                "findings": self.findings,
                "outcome": outcome,
                "limitations": arguments.get("limitations", []),
            }
        )

    def typed_report(self) -> ResearchReport:
        report = json.loads((self.directory / "report.json").read_bytes())
        return ResearchReport(
            tuple(
                ResearchFinding(
                    row["subject"],
                    row["criterion"],
                    row.get("value"),
                    tuple(self.observed.get(key, "0" * 64) for key in row["citations"]),
                )
                for row in report["findings"]
            )
        )

    def accept(self, report: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
        checks = {
            "saved_report": report is not None,
            "model_reopened_report": self.report_read,
            "constraints_read": self.state["constraints_read"],
            "pre_search_plan": bool(self.state["plan"]),
            "search_executed": self.state["searched"],
        }
        return all(checks.values()), checks

    def research_verification(
        self, attempt: ToolUseAttempt, report: ResearchReport
    ) -> ResearchVerification:
        identities = {key: content_hash(value) for key, value in self.sources.items()}
        checks = tuple(
            ResearchCheck(
                row["subject"],
                row["criterion"],
                row["value"],
                tuple(identities[key] for key in row["sources"]),
            )
            for row in self.row["research_checks"]
        )
        return ResearchVerification(self.independent_verification(attempt), report.digest, checks)
