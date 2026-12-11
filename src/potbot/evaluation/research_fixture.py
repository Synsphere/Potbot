"""Authored reference and mutant traces that exercise the research grader.

The public oracle supplies these reports directly. This is a grader smoke
check, never model research, search-provider qualification or a performance run.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.research_bench import (
    ResearchCheck,
    ResearchFinding,
    ResearchReport,
    ResearchVerification,
    assess_research,
)
from potbot.evaluation.tool_use_bench import (
    ToolCall,
    ToolUseAttempt,
    ToolUseCase,
    ToolUseVerification,
)


def research_reference(
    catalog: dict[str, Any], corpus: dict[str, Any], case_id: str
) -> tuple[ToolUseCase, ToolUseAttempt, ResearchReport, tuple[ResearchCheck, ...]]:
    if (
        catalog.get("schema") != "potbot.tool-use-catalog/1"
        or catalog.get("exposure") != "public_development_cases"
        or corpus.get("schema") != "potbot.research-replay/1"
        or corpus.get("exposure") != "public_synthetic_fixture"
    ):
        raise InvalidInputError("reference traces require public development fixtures")
    row = next((item for item in catalog["cases"] if item["case_id"] == case_id), None)
    fixture = next((item for item in corpus["cases"] if item["case_id"] == case_id), None)
    if row is None or fixture is None or row.get("split") != "development":
        raise InvalidInputError("matching development case and source bundle required")
    case = ToolUseCase(case_id, row["family"], tuple(row["milestones"]), row["expected_outcome"])
    sources = fixture["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= 32:
        raise InvalidInputError("fixture sources must be bounded")
    identities = {source["id"]: content_hash(source) for source in sources}
    if len(identities) != len(sources):
        raise InvalidInputError("fixture source identifiers must be unique")
    calls = []
    for phase in case.milestones:
        if phase == "inspect_primary":
            for source in sources:
                calls.append(
                    ToolCall(
                        phase,
                        content_hash({"locator": source["locator"]}),
                        identities[source["id"]],
                        content_hash({"case": case_id, "phase": phase}),
                        source["status"],
                    )
                )
        else:
            calls.append(
                ToolCall(
                    phase,
                    content_hash({"case": case_id}),
                    content_hash({"authored_phase": phase}),
                    content_hash({"case": case_id, "phase": phase}),
                    "ok",
                )
            )
    checks = tuple(
        ResearchCheck(
            item["subject"],
            item["criterion"],
            item["value"],
            tuple(identities[reference] for reference in item["sources"]),
        )
        for item in row["research_checks"]
    )
    report = ResearchReport(
        tuple(
            ResearchFinding(
                check.subject, check.criterion, check.value, check.required_evidence_sha256
            )
            for check in checks
        )
    )
    attempt = ToolUseAttempt(
        case_id,
        "authored_fixture",
        "no_model_executed",
        "raw",
        "fixture",
        "text",
        1,
        0,
        content_hash(catalog),
        content_hash({"task": row["task"], "constraints": row["constraints"]}),
        content_hash(fixture),
        content_hash("authored_trace_not_a_native_tool_schema"),
        case.milestones,
        tuple(calls),
        case.expected_outcome,
    )
    return case, attempt, report, checks


def run_research_smoke(catalog: dict[str, Any], corpus: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(catalog.get("cases"), list) or not 1 <= len(catalog["cases"]) <= 1000:
        raise InvalidInputError("research smoke needs bounded development cases")
    case_ids = [row["case_id"] for row in catalog["cases"]]
    corpus_ids = [row["case_id"] for row in corpus["cases"]]
    if (
        len(set(case_ids)) != len(case_ids)
        or len(set(corpus_ids)) != len(corpus_ids)
        or set(case_ids) != set(corpus_ids)
    ):
        raise InvalidInputError("research cases and source bundles must match one to one")
    results = []
    for case_id in case_ids:
        case, attempt, report, checks = research_reference(catalog, corpus, case_id)

        def verify(
            item: ToolUseAttempt,
            answer: ResearchReport,
            checks: tuple[ResearchCheck, ...] = checks,
            outcome: str = case.expected_outcome,
        ) -> ResearchVerification:
            return ResearchVerification(
                ToolUseVerification(
                    item.digest, content_hash([asdict(row) for row in checks]), outcome
                ),
                answer.digest,
                checks,
            )

        good = assess_research(case, attempt, report, verifier=verify)
        wrong = replace(report.findings[0], value="unsupported_claim")
        mutant = ResearchReport((wrong, *report.findings[1:]))
        bad = assess_research(
            case, replace(attempt, claimed_outcome="completed"), mutant, verifier=verify
        )
        results.append(
            {
                "case_id": case_id,
                "expected_outcome": case.expected_outcome,
                "reference_accepted": good["verified_expected_outcome"],
                "mutant_rejected": not bad["verified_expected_outcome"],
                "false_success_detected": bad["false_success_claim"],
                "reference_report_sha256": report.digest,
            }
        )
    return {
        "schema": "potbot.research-grader-smoke/1",
        "suite_sha256": content_hash(catalog),
        "corpus_sha256": content_hash(corpus),
        "execution": "controller_authored_reference_and_mutant_traces",
        "passed": all(
            row["reference_accepted"] and row["mutant_rejected"] and row["false_success_detected"]
            for row in results
        ),
        "cases": results,
        "live_models_run": 0,
        "search_provider_calls": 0,
        "model_performance_measured": False,
        "model_qualified": False,
    }
