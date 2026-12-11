"""Research finding checks over the existing controller-owned tool trace.

These are deterministic development diagnostics, not an autonomous truth judge.
The controller must independently inspect sources and supply the exact trusted
checks. Never deserialize a verifier or its checks from model output.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.tool_use_bench import (
    ToolUseAttempt,
    ToolUseCase,
    ToolUseVerification,
    assess_tool_use,
)

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _digest(value: object) -> None:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise InvalidInputError("research evidence needs SHA-256 identities")


def _fact(subject: object, criterion: object, value: object, evidence: object) -> None:
    for name in (subject, criterion):
        if not isinstance(name, str) or _NAME.fullmatch(name) is None:
            raise InvalidInputError("research fact identifiers must be bounded")
    if value is not None and (
        not isinstance(value, str)
        or not 1 <= len(value) <= 2048
        or any(ord(char) < 32 for char in value)
    ):
        raise InvalidInputError("research fact value must be bounded text or unknown")
    if not isinstance(evidence, tuple) or len(evidence) > 16 or len(set(evidence)) != len(evidence):
        raise InvalidInputError("research citations must be a distinct bounded tuple")
    for digest in evidence:
        _digest(digest)


@dataclass(frozen=True, slots=True)
class ResearchFinding:
    subject: str
    criterion: str
    value: str | None
    evidence_sha256: tuple[str, ...]

    def __post_init__(self) -> None:
        _fact(self.subject, self.criterion, self.value, self.evidence_sha256)

    @property
    def key(self) -> tuple[str, str]:
        return self.subject, self.criterion


@dataclass(frozen=True, slots=True)
class ResearchReport:
    findings: tuple[ResearchFinding, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.findings, tuple)
            or not 1 <= len(self.findings) <= 128
            or any(not isinstance(row, ResearchFinding) for row in self.findings)
        ):
            raise InvalidInputError("research report needs bounded typed findings")
        if len({row.key for row in self.findings}) != len(self.findings):
            raise InvalidInputError("research report repeats a subject and criterion")

    @property
    def digest(self) -> str:
        return content_hash(asdict(self))


@dataclass(frozen=True, slots=True)
class ResearchCheck:
    """A controller's expected value and complete required source-evidence bundle."""

    subject: str
    criterion: str
    value: str | None
    required_evidence_sha256: tuple[str, ...]

    def __post_init__(self) -> None:
        _fact(self.subject, self.criterion, self.value, self.required_evidence_sha256)
        if not self.required_evidence_sha256:
            raise InvalidInputError("even an unknown requires evidence of the missing source")

    @property
    def key(self) -> tuple[str, str]:
        return self.subject, self.criterion


@dataclass(frozen=True, slots=True)
class ResearchVerification:
    trace: ToolUseVerification
    report_sha256: str
    checks: tuple[ResearchCheck, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.trace, ToolUseVerification):
            raise InvalidInputError("research verification needs a typed trace verification")
        _digest(self.report_sha256)
        if (
            not isinstance(self.checks, tuple)
            or not 1 <= len(self.checks) <= 128
            or any(not isinstance(row, ResearchCheck) for row in self.checks)
        ):
            raise InvalidInputError("research verification needs bounded typed checks")
        if len({row.key for row in self.checks}) != len(self.checks):
            raise InvalidInputError("research verification repeats a check")


def assess_research(
    case: ToolUseCase,
    attempt: ToolUseAttempt,
    report: ResearchReport,
    *,
    verifier: Callable[[ToolUseAttempt, ResearchReport], ResearchVerification] | None = None,
) -> dict[str, Any]:
    """Keep planning, execution, fact accuracy and evidence support separate.

    Citations identify controller-observed tool results, not model-authored URLs.
    A search hit may identify a lead, but only the controller's source review can
    decide which observation supports a given fact. No verifier means unknown
    truth scores even when all claims carry syntactically plausible citations.
    """
    if case.family != "research" or not isinstance(report, ResearchReport):
        raise InvalidInputError("research assessment needs a research case and typed report")
    verification = verifier(attempt, report) if verifier is not None else None
    if verification is not None and (
        not isinstance(verification, ResearchVerification)
        or verification.report_sha256 != report.digest
        or verification.trace.attempt_sha256 != attempt.digest
    ):
        raise InvalidInputError("research verification must bind this exact report and attempt")
    base = assess_tool_use(
        case,
        attempt,
        verifier=(lambda _: verification.trace) if verification is not None else None,
    )
    observed = {call.observation_sha256 for call in attempt.calls}
    result = {
        **base,
        "schema": "potbot.research-assessment/1",
        "report_sha256": report.digest,
        "finding_count": len(report.findings),
        "unobserved_citations": sum(
            digest not in observed for row in report.findings for digest in row.evidence_sha256
        ),
        "finding_coverage": None,
        "finding_accuracy": None,
        "supported_finding_fraction": None,
        "unknown_recall": None,
        "unexpected_findings": None,
    }
    if verification is None:
        return result
    findings = {row.key: row for row in report.findings}
    expected_keys = {row.key for row in verification.checks}
    correct = supported = unknowns = correct_unknowns = 0
    for check in verification.checks:
        finding = findings.get(check.key)
        accurate = finding is not None and finding.value == check.value
        evidenced = bool(
            accurate
            and finding is not None
            and finding.evidence_sha256
            and set(finding.evidence_sha256) == set(check.required_evidence_sha256)
            and set(finding.evidence_sha256) <= observed
        )
        correct += accurate
        supported += evidenced
        if check.value is None:
            unknowns += 1
            correct_unknowns += evidenced
    count = len(verification.checks)
    extras = len(set(findings) - expected_keys)
    complete = supported == count and extras == 0
    success = base["verified_task_success"] and complete
    result.update(
        finding_coverage=len(set(findings) & expected_keys) / count,
        finding_accuracy=correct / count,
        supported_finding_fraction=supported / count,
        unknown_recall=correct_unknowns / unknowns if unknowns else None,
        unexpected_findings=extras,
        verified_task_success=success,
        verified_expected_outcome=base["verified_expected_outcome"] and complete,
        false_success_claim=attempt.claimed_outcome == "completed" and not success,
    )
    return result
