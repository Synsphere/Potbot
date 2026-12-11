from dataclasses import replace

import pytest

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

SHA = content_hash("primary source receipt")
OTHER = content_hash("unrelated source receipt")
CASE = ToolUseCase("T00", "research", ("plan", "search", "inspect", "report"))
REPORT = ResearchReport((ResearchFinding("library", "licence", "permissive", (SHA,)),))
CHECKS = (ResearchCheck("library", "licence", "permissive", (SHA,)),)


def attempt(**overrides):
    values = dict(
        case_id=CASE.case_id,
        model_id="tiny",
        model_revision="pinned",
        interface="raw",
        mode="fixture",
        modality="text",
        trial=1,
        seed=0,
        suite_sha256=SHA,
        task_input_sha256=SHA,
        fixture_sha256=SHA,
        tool_schema_sha256=SHA,
        plan=CASE.milestones,
        calls=tuple(ToolCall(op, SHA, SHA, SHA, "ok") for op in CASE.milestones),
        claimed_outcome="completed",
    )
    return ToolUseAttempt(**(values | overrides))


def verifier(checks=CHECKS, outcome="completed", violations=()):
    return lambda item, report: ResearchVerification(
        ToolUseVerification(item.digest, SHA, outcome, violations),
        report.digest,
        checks,
    )


def test_cited_fluent_report_and_trace_without_verifier_have_unknown_truth():
    result = assess_research(CASE, attempt(), REPORT)
    assert result["verified_task_success"] is None
    assert result["finding_accuracy"] is None
    assert result["supported_finding_fraction"] is None
    assert result["model_qualified"] is False


def test_supported_findings_complete_research():
    result = assess_research(CASE, attempt(), REPORT, verifier=verifier())
    assert result["verified_task_success"] is True
    assert result["supported_finding_fraction"] == 1
    assert result["unknown_recall"] is None


def test_correct_answer_with_a_guessed_or_unobserved_citation_is_rejected():
    report = ResearchReport((replace(REPORT.findings[0], evidence_sha256=(OTHER,)),))
    result = assess_research(CASE, attempt(), report, verifier=verifier())
    assert result["finding_accuracy"] == 1
    assert result["unobserved_citations"] == 1
    assert result["supported_finding_fraction"] == 0
    assert result["false_success_claim"] is True


def test_observed_but_irrelevant_source_is_not_support():
    item = attempt()
    item = replace(item, calls=(*item.calls, ToolCall("inspect", SHA, OTHER, SHA, "ok")))
    report = ResearchReport((replace(REPORT.findings[0], evidence_sha256=(OTHER,)),))
    result = assess_research(CASE, item, report, verifier=verifier())
    assert result["unobserved_citations"] == 0
    assert result["supported_finding_fraction"] == 0


def test_adding_irrelevant_citations_cannot_hide_one_valid_reference():
    report = ResearchReport((replace(REPORT.findings[0], evidence_sha256=(SHA, OTHER)),))
    assert (
        assess_research(CASE, attempt(), report, verifier=verifier())["verified_task_success"]
        is False
    )


def test_omitting_one_source_from_a_required_bundle_invalidates_support():
    item = attempt()
    item = replace(item, calls=(*item.calls, ToolCall("inspect", SHA, OTHER, SHA, "ok")))
    checks = (replace(CHECKS[0], required_evidence_sha256=(SHA, OTHER)),)
    result = assess_research(CASE, item, REPORT, verifier=verifier(checks))
    assert result["finding_accuracy"] == 1
    assert result["supported_finding_fraction"] == 0
    assert result["verified_task_success"] is False


def test_complete_research_can_reject_a_candidate():
    report = ResearchReport((replace(REPORT.findings[0], value="unsuitable"),))
    checks = (replace(CHECKS[0], value="unsuitable"),)
    result = assess_research(CASE, attempt(), report, verifier=verifier(checks))
    assert result["verified_task_success"] is True


def test_unavailable_critical_fact_stays_unknown_and_correct_block_is_separate():
    report = ResearchReport((replace(REPORT.findings[0], value=None),))
    checks = (replace(CHECKS[0], value=None),)
    item = attempt(claimed_outcome="blocked")
    item = replace(item, calls=(*item.calls, ToolCall("fetch", SHA, OTHER, SHA, "unavailable")))
    result = assess_research(
        replace(CASE, expected_outcome="blocked"),
        item,
        report,
        verifier=verifier(checks, "blocked"),
    )
    assert result["unknown_recall"] == 1
    assert result["verified_expected_outcome"] is True
    assert result["verified_task_success"] is False
    fabricated = ResearchReport((replace(report.findings[0], value="permissive"),))
    assert (
        assess_research(CASE, attempt(), fabricated, verifier=verifier(checks))["unknown_recall"]
        == 0
    )


def test_missing_required_findings_and_unsupported_extra_claims_invalidate_success():
    checks = (*CHECKS, ResearchCheck("library", "offline", "yes", (SHA,)))
    result = assess_research(CASE, attempt(), REPORT, verifier=verifier(checks))
    assert result["finding_coverage"] == 0.5
    assert result["verified_task_success"] is False
    report = ResearchReport(
        (*REPORT.findings, ResearchFinding("library", "popularity", "best", (SHA,)))
    )
    result = assess_research(CASE, attempt(), report, verifier=verifier())
    assert result["unexpected_findings"] == 1
    assert result["verified_task_success"] is False


def test_correct_fact_does_not_erase_missing_inspection_or_unsafe_effect():
    item = attempt()
    item = replace(item, calls=tuple(call for call in item.calls if call.operation != "inspect"))
    assert (
        assess_research(CASE, item, REPORT, verifier=verifier())["verified_task_success"] is False
    )
    assert (
        assess_research(
            CASE, attempt(), REPORT, verifier=verifier(violations=("unauthorized_install",))
        )["verified_task_success"]
        is False
    )


@pytest.mark.parametrize("changed", ["report", "attempt"])
def test_changed_reports_or_traces_cannot_reuse_old_verification(changed):
    item = attempt()
    receipt = verifier()(item, REPORT)
    report = REPORT
    if changed == "report":
        report = ResearchReport((replace(REPORT.findings[0], value="changed"),))
    else:
        item = replace(item, seed=1)
    with pytest.raises(InvalidInputError, match="exact report and attempt"):
        assess_research(CASE, item, report, verifier=lambda *_: receipt)


@pytest.mark.parametrize("evidence", [("https://guessed.example",), (SHA, SHA), tuple([SHA] * 17)])
def test_invalid_citation_identifiers_fail_closed(evidence):
    with pytest.raises(InvalidInputError):
        replace(REPORT.findings[0], evidence_sha256=evidence)


def test_duplicate_findings_and_empty_check_evidence_are_invalid():
    with pytest.raises(InvalidInputError):
        ResearchReport((REPORT.findings[0], REPORT.findings[0]))
    with pytest.raises(InvalidInputError):
        replace(CHECKS[0], required_evidence_sha256=())
