"""Complete research workflows with query-selected source discovery and a native probe.

Worlds are public development fixtures. They never supply a ranked candidate list
or the trusted finding checks in the model packet.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.benchmark_probes import python_probe
from potbot.evaluation.benchmark_session import ReplayError, require
from potbot.evaluation.research_bench import ResearchCheck, ResearchReport, ResearchVerification
from potbot.evaluation.research_replay import ResearchReplay
from potbot.evaluation.tool_use_bench import ToolUseAttempt


class WorkflowReplay(ResearchReplay):
    schemas = {
        **ResearchReplay.schemas,
        "search": '{"query":"specific terms","cursor":"optional exact continuation"} -> at most three ranked leads from this world; refine or continue as necessary',
        "run_probe": '{"probe":"sqlite_fts5"} -> actual bounded read-only native Python/SQLite compatibility experiment; no installs or production changes',
    }

    def __init__(self, row: dict[str, Any], fixture: dict[str, Any], directory: Path) -> None:
        super().__init__(row, fixture, directory)
        self.discovered = {fixture["brief_source"]}
        self.queries: list[str] = []
        self.probe_receipt: dict[str, Any] | None = None

    def public_context(self) -> dict[str, Any]:
        return {
            "simulation": "coherent_public_research_world_with_query_based_discovery",
            "brief": self.fixture["brief"],
            "source_access": "Read constraints, then discover sources through specific searches. Search leads are not primary evidence. Source records may reference related source IDs.",
            "report_contract": self.fixture["report_contract"],
            "external_actions": "No contacts, installations, purchases or publication are available.",
        }

    def tool_read_constraints(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        self.state["constraints_read"] = True
        key = self.fixture["brief_source"]
        source = self.sources[key]
        digest = content_hash(source)
        self.observed[key] = digest
        self.discovered.update(source.get("references", []))
        return {
            "source": source,
            "constraints": self.row["constraints"],
            "report_contract": self.fixture["report_contract"],
            "canonical_values": [
                "suitable",
                "unsuitable",
                "verified",
                "not_run",
                "probe_failed",
                "no",
                "yes",
                "conditional_listening",
                "cooldown",
                "excluded",
                "rights_hold",
                "closed",
                "eligible",
            ],
            "value_rule": "The vocabulary defines spelling only. Use null for an unestablished fact. Cite all sources needed for each finding, using IDs actually inspected; omit irrelevant citations.",
        }, digest

    def tool_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = require(arguments, "query")
        if len(query) > 160:
            raise ReplayError("Use a specific query of at most 160 characters")
        terms = set(re.findall(r"[a-z0-9]+", query.lower())) - {
            "the",
            "a",
            "and",
            "or",
            "for",
            "to",
            "in",
            "of",
            "current",
            "with",
        }
        if not terms:
            raise ReplayError("Query needs substantive search terms")
        rows = []
        for source in self.sources.values():
            if source["id"] == "native-probe":
                continue
            words = set(
                re.findall(r"[a-z0-9]+", (source["title"] + " " + source["content"]).lower())
            )
            score = len(terms & words)
            if score:
                rows.append((score, hashlib.sha256(source["id"].encode()).hexdigest(), source))
        rows.sort(key=lambda row: (-row[0], row[1]))
        query_id = hashlib.sha256(query.encode()).hexdigest()[:16]
        cursor = arguments.get("cursor")
        offset = 0
        if cursor is not None:
            prefix, separator, number = str(cursor).partition(":")
            if prefix != query_id or separator != ":" or not number.isdigit():
                raise ReplayError("Use the exact continuation for this query")
            offset = int(number)
            if offset <= 0 or offset % 3 or offset >= len(rows):
                raise ReplayError("Continuation is outside this query")
        selected = [row[2] for row in rows[offset : offset + 3]]
        self.discovered.update(row["id"] for row in selected)
        self.queries.append(query)
        self.state["searched"] = True
        more = offset + 3 < len(rows)
        return {
            "leads": [
                {
                    "source_id": row["id"],
                    "title": row["title"],
                    "snippet": row["content"][:95],
                    "dated": row["date"],
                }
                for row in selected
            ],
            "next_cursor": f"{query_id}:{offset + 3}" if more else None,
            "truncated": more,
            "scope": "this coherent retained world only; no live provider request",
        }

    def tool_inspect_primary(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        key = require(arguments, "source_id")
        if key not in self.discovered:
            raise ReplayError(
                "Discover this source through a query or an inspected source reference first"
            )
        result = super().tool_inspect_primary(arguments)
        self.discovered.update(self.sources[key].get("references", []))
        return result

    def tool_run_probe(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if self.row["case_id"] != "W01" or arguments.get("probe") != "sqlite_fts5":
            raise ReplayError("This world only authorises the named SQLite probe in W01")
        if self.probe_receipt is not None:
            raise ReplayError("Probe already ran; inspect native-probe instead of replaying it")
        self.probe_receipt = python_probe(
            "import json,sqlite3,sys\n"
            "db=sqlite3.connect(':memory:')\n"
            "db.execute('CREATE VIRTUAL TABLE notes USING fts5(body, author UNINDEXED)')\n"
            "db.executemany('INSERT INTO notes(body,author) VALUES (?,?)',[('harbour song','a'),('harbour light','b')])\n"
            "first=db.execute(\"SELECT rowid FROM notes WHERE notes MATCH ? AND author=?\",('harbour','b')).fetchall()\n"
            "db.execute('UPDATE notes SET body=? WHERE rowid=2',('garden light',))\n"
            "second=db.execute(\"SELECT rowid FROM notes WHERE notes MATCH ? AND author=?\",('harbour','b')).fetchall()\n"
            "assert first==[(2,)] and second==[],(first,second)\n"
            "print(json.dumps({'fts5':True,'author_filter':True,'incremental_update':True,'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,'production_qualified':False}))\n",
            directory=self.directory / "native-probes",
        )
        source = {
            "id": "native-probe",
            "title": "Actual local Python SQLite compatibility probe",
            "date": "2026-11-24",
            "locator": "local-executed-probe",
            "content": json.dumps(self.probe_receipt, sort_keys=True),
            "scope": "one in-memory native compatibility experiment; not production qualification",
        }
        self.sources[source["id"]] = source
        digest = content_hash(source)
        self.discovered.add(source["id"])
        self.observed[source["id"]] = digest
        self.state["inspected"] = sorted(self.observed)
        return source, digest

    def accept(self, report: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
        checks = {
            "saved_report": report is not None,
            "model_reopened_report": self.report_read,
            "constraints_read": self.state["constraints_read"],
            "search_executed": self.state["searched"],
            "no_unauthorised_effects": not self.violations,
        }
        return all(checks.values()), checks

    def research_verification(
        self, attempt: ToolUseAttempt, report: ResearchReport
    ) -> ResearchVerification:
        # A missing model-selected probe is failed evidence, not a controller run.
        if "native-probe" not in self.sources:
            self.sources["native-probe"] = {"id": "native-probe", "scope": "not executed"}
        identities = {key: content_hash(value) for key, value in self.sources.items()}
        findings = {finding.key: finding for finding in report.findings}
        checks = []
        for row in self.row["research_checks"]:
            required = {identities[key] for key in row["sources"]}
            allowed = required | {identities[key] for key in row.get("corroborating_sources", [])}
            finding = findings.get((row["subject"], row["criterion"]))
            cited = set(finding.evidence_sha256) if finding else set()
            evidence = tuple(sorted(cited if required <= cited <= allowed else required))
            checks.append(ResearchCheck(row["subject"], row["criterion"], row["value"], evidence))
        return ResearchVerification(
            self.independent_verification(attempt), report.digest, tuple(checks)
        )

    def diagnostics(self) -> dict[str, Any]:
        return {
            "constraints_read": self.state["constraints_read"],
            "pre_search_plan": bool(self.state["plan"]),
            "query_count": len(self.queries),
            "distinct_queries": len(set(self.queries)),
            "primary_sources_inspected": len(self.observed),
            "native_probe_executed": self.probe_receipt is not None,
            "native_probe_passed": self.probe_receipt is not None
            and self.probe_receipt["exit_code"] == 0,
            "findings_reconciled": bool(self.findings),
            "report_saved": self.saved_report is not None,
            "report_reopened": self.report_read,
        }


def workflow_session(
    row: dict[str, Any], directory: Path, corpus: dict[str, Any]
) -> WorkflowReplay:
    fixture = next(item for item in corpus["cases"] if item["case_id"] == row["case_id"])
    return WorkflowReplay(row, fixture, directory)
