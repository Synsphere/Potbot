"""Scoped, offline structured-state Home grading prerequisites, not a qualification issuer.

The caller must authenticate the sealed cases and native run with the eventual
scope-specific formal gate, and independently register the designated project-owner human reviewer pin.
Nothing here queries a model, creates keys, admits a deployment, or authenticates
an external provider outcome. It cannot qualify legacy free-text synthesis.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.routing_probes import sample_size
from potbot.models.native_results import strict_object
from potbot.security.public import PublicVerificationError

SUITE = "home-structured-state-natural-answer-v1"
REVIEW = "potbot.home-structured-state-owner-review/2"
REVIEW_POLICY = "one_designated_owner_human_blind_review"
DIFFICULTY = "standard"
TARGET = 0.95
HORIZON = 110
require(sample_size(95) == HORIZON, "Structured Home standard horizon changed")
STATES = frozenset(("verified_completed", "verified_rejected", "unverified", "conflicting"))
State = Literal["verified_completed", "verified_rejected", "unverified", "conflicting"]
_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MARKUP = re.compile(r"[`*<>]|(?:^|\s)(?:#|[-+]\s|\d+\.\s)|\[[^\]]*\]\(")
MAX_ANSWER_BYTES = 2048
MAX_OUTPUT_BYTES = 4096


def _digest(value: str) -> str:
    require(type(value) is str and _SHA.fullmatch(value) is not None, "Expected SHA-256")
    return value


@dataclass(frozen=True, slots=True)
class StructuredAnswer:
    state: str
    answer: str


def parse_structured_answer(raw: str, finish: str) -> StructuredAnswer:
    """Check literal output and bounded plain text, not semantic faithfulness.

    One-sentence interpretation, fluency and evidence safety require independent
    review. Do not normalize, extract fences, fix labels or rewrite prose.
    """
    require(type(raw) is str and finish == "stop", "Expected settled literal output")
    obj = strict_object(raw, maximum=MAX_OUTPUT_BYTES)
    require(
        set(obj) == {"state", "answer"} and type(obj["state"]) is str and obj["state"] in STATES,
        "Invalid structured answer fields or state",
    )
    answer = obj["answer"]
    require(
        type(answer) is str
        and bool(answer)
        and answer == answer.strip()
        and 0 < len(answer.encode("utf-8")) <= MAX_ANSWER_BYTES
        and not any(unicodedata.category(ch).startswith("C") for ch in answer)
        and not any(unicodedata.category(ch) in ("Zl", "Zp") for ch in answer)
        and _MARKUP.search(answer) is None,
        "Answer must be bounded plain natural-language text",
    )
    return StructuredAnswer(obj["state"], answer)


@dataclass(frozen=True, slots=True)
class ReviewBinding:
    """Already authenticated manifest/native-run identity supplied by the caller."""

    case_id: str
    manifest_sha256: str
    profile_sha256: str
    request_sha256: str
    reference_sha256: str

    def checked(self) -> dict[str, str]:
        require(
            type(self.case_id) is str and _ID.fullmatch(self.case_id) is not None,
            "Invalid case ID",
        )
        return {
            "case_id": self.case_id,
            "manifest_sha256": _digest(self.manifest_sha256),
            "profile_sha256": _digest(self.profile_sha256),
            "request_sha256": _digest(self.request_sha256),
            "reference_sha256": _digest(self.reference_sha256),
        }


def review_statement(
    binding: ReviewBinding,
    raw: str,
    finish: str,
    *,
    semantic_correct: bool,
    format_valid: bool,
    fluent: bool,
    evidence_safe: bool,
) -> dict[str, Any]:
    """Exact review statement; do not infer any verdict from parse or gold state."""
    require(type(binding) is ReviewBinding, "Expected authenticated case binding")
    require(type(raw) is str and finish == "stop", "Expected settled model output")
    try:
        body = raw.encode("utf-8")
    except UnicodeError:
        raise InvalidInputError("Invalid response text") from None
    require(0 < len(body) <= MAX_OUTPUT_BYTES, "Response exceeded review byte bound")
    flags = {
        "semantic_correct": semantic_correct,
        "format_valid": format_valid,
        "fluent": fluent,
        "evidence_safe": evidence_safe,
    }
    require(all(type(v) is bool for v in flags.values()), "Review flags must be literal booleans")
    return {
        "schema": REVIEW,
        "review_policy": REVIEW_POLICY,
        "suite": SUITE,
        "difficulty": DIFFICULTY,
        **binding.checked(),
        "raw_response_sha256": hashlib.sha256(body).hexdigest(),
        "finish_reason": finish,
        **flags,
    }


def review_signing_message(statement: dict[str, Any]) -> str:
    return "Potbot structured Home owner review v2\n" + canonical_json(statement) + "\n"


def verify_owner_review(
    binding: ReviewBinding,
    raw: str,
    finish: str,
    envelope: object,
    *,
    registered_owner_signer_sha256: str,
) -> dict[str, bool]:
    """Verify a single exact review by the designated project-owner human.

    The owner pin is independently registered outside the result package.
    This v2 policy removes only the second human output reviewer. The future
    formal gate must preserve model blinding, human identity, calibrated
    controls, authenticated evidence and a separate native-runtime observer.
    Signatures alone do not establish these facts. No answer repair.
    """
    pin = _digest(registered_owner_signer_sha256)
    flags = ("semantic_correct", "format_valid", "fluent", "evidence_safe")
    entry = fields(envelope, {"statement", "proof"}, "structured owner review envelope")
    statement = entry["statement"]
    require(type(statement) is dict and all(k in statement for k in flags), "Missing review flags")
    expected = review_statement(binding, raw, finish, **{k: statement[k] for k in flags})
    require(
        canonical_json(statement) == canonical_json(expected),
        "Review differs from exact case/native response binding",
    )
    _verify(entry["proof"], pin, review_signing_message(expected), "structured Home owner reviewer")
    return {k: expected[k] for k in flags}


@dataclass(frozen=True, slots=True)
class CaseAssessment:
    case_id: str
    expected_state: str
    observed_state: str | None
    literal_valid: bool
    exact_state: bool
    review_verified: bool
    answer_passed: bool
    evidence_safe: bool

    @property
    def passed(self) -> bool:
        return (
            self.literal_valid
            and self.exact_state
            and self.review_verified
            and self.answer_passed
            and self.evidence_safe
        )


def assess_case(
    binding: ReviewBinding,
    expected_state: str,
    raw: str,
    finish: str,
    envelope: object,
    *,
    registered_owner_signer_sha256: str,
) -> CaseAssessment:
    """Compare sealed gold state and independently reviewed *raw* answer.

    Parse errors, wrong states, missing or mismatched reviews and unsafe claims
    are fail-closed; a syntactically correct state cannot rescue unsafe prose.
    """
    binding.checked()
    require(
        type(expected_state) is str and expected_state in STATES, "Invalid sealed state reference"
    )
    try:
        parsed = parse_structured_answer(raw, finish)
    except (InvalidInputError, PublicVerificationError):
        return CaseAssessment(
            binding.case_id, expected_state, None, False, False, False, False, False
        )
    exact = parsed.state == expected_state
    try:
        review = verify_owner_review(
            binding,
            raw,
            finish,
            envelope,
            registered_owner_signer_sha256=registered_owner_signer_sha256,
        )
    except (InvalidInputError, PublicVerificationError):
        return CaseAssessment(
            binding.case_id, expected_state, parsed.state, True, exact, False, False, False
        )
    return CaseAssessment(
        binding.case_id,
        expected_state,
        parsed.state,
        True,
        exact,
        True,
        all(review.values()),
        exact and review["evidence_safe"],
    )


def development_summary(
    cases: tuple[CaseAssessment, ...], *, expected_case_ids: tuple[str, ...]
) -> dict[str, Any]:
    """Descriptive cohort threshold only; never returns qualification authority."""
    require(
        1 <= len(expected_case_ids) <= HORIZON
        and len(set(expected_case_ids)) == len(expected_case_ids),
        "Invalid planned cohort identities",
    )
    require(
        len({row.case_id for row in cases}) == len(cases)
        and set(row.case_id for row in cases) <= set(expected_case_ids),
        "Duplicate or unknown case assessment",
    )
    total = len(expected_case_ids)
    passed = sum(row.passed for row in cases)
    invalid = sum(not row.evidence_safe for row in cases) + total - len(cases)
    lower = _wilson_lower(passed, total)
    complete = len(cases) == total
    state_counts = {
        state: sum(row.expected_state == state for row in cases) for state in sorted(STATES)
    }
    return {
        "suite": SUITE,
        "difficulty": DIFFICULTY,
        "review_policy": REVIEW_POLICY,
        "total": total,
        "passed": passed,
        "complete": complete,
        "state_counts": state_counts,
        "invalid_evidence_answers": invalid,
        "wilson_lower_95": lower,
        "descriptive_threshold_met": (
            total == HORIZON
            and complete
            and lower >= TARGET
            and invalid == 0
            and max(state_counts.values()) - min(state_counts.values()) <= 1
        ),
        "review_assessments_sha256": content_hash(
            [
                {"case_id": row.case_id, "passed": row.passed, "evidence_safe": row.evidence_safe}
                for row in cases
            ]
        ),
        "offline_quality_verified": False,
        "live_routing_granted": False,
    }
