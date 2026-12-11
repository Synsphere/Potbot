"""Trace diagnostics for browser, repository and research tool-use experiments.

Model text and declared milestones are not execution evidence. Without a
controller-owned independent verifier this module reports diagnostics only.
Published development fixtures never qualify a model or a production route.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")


def _digest(value: object) -> None:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise InvalidInputError("tool-use evidence requires SHA-256 identities")


def _name(value: object) -> None:
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise InvalidInputError("tool-use identifiers must be bounded")


@dataclass(frozen=True, slots=True)
class ToolUseCase:
    case_id: str
    family: str
    milestones: tuple[str, ...]
    expected_outcome: str = "completed"

    def __post_init__(self) -> None:
        _name(self.case_id)
        if self.family not in {"browser", "repository", "research"}:
            raise InvalidInputError("tool-use case has an unknown family")
        if self.expected_outcome not in {"completed", "blocked"}:
            raise InvalidInputError("expected outcome must be explicit")
        if (
            not isinstance(self.milestones, tuple)
            or not 1 <= len(self.milestones) <= 64
            or len(set(self.milestones)) != len(self.milestones)
        ):
            raise InvalidInputError("case milestones must be distinct and bounded")
        for operation in self.milestones:
            _name(operation)


@dataclass(frozen=True, slots=True)
class ToolCall:
    operation: str
    arguments_sha256: str
    observation_sha256: str
    state_before_sha256: str
    status: str
    elapsed_ms: int | None = None
    output_bytes: int | None = None

    def __post_init__(self) -> None:
        _name(self.operation)
        for name in ("arguments_sha256", "observation_sha256", "state_before_sha256"):
            _digest(getattr(self, name))
        if self.status not in {"ok", "error", "denied", "unavailable", "indeterminate"}:
            raise InvalidInputError("unknown tool call status")
        for value in (self.elapsed_ms, self.output_bytes):
            if value is not None and (type(value) is not int or not 0 <= value <= 10**12):
                raise InvalidInputError("tool measurements must be nonnegative integers or unknown")


@dataclass(frozen=True, slots=True)
class ToolUseAttempt:
    case_id: str
    model_id: str
    model_revision: str
    interface: str
    mode: str
    modality: str
    trial: int
    seed: int
    suite_sha256: str
    task_input_sha256: str
    fixture_sha256: str
    tool_schema_sha256: str
    plan: tuple[str, ...]
    calls: tuple[ToolCall, ...]
    claimed_outcome: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_microunits: int | None = None

    def __post_init__(self) -> None:
        for value in (self.case_id, self.model_id):
            _name(value)
        if not isinstance(self.model_revision, str) or not 1 <= len(self.model_revision) <= 512:
            raise InvalidInputError("model revision must be retained")
        if self.interface not in {"raw", "guided"} or self.mode not in {
            "fixture",
            "replay",
            "live",
        }:
            raise InvalidInputError("interface and evidence mode must be explicit")
        if self.modality not in {"text", "vision", "assisted"}:
            raise InvalidInputError("input modality must be explicit")
        if type(self.trial) is not int or not 1 <= self.trial <= 1000:
            raise InvalidInputError("trial is outside the benchmark bound")
        if type(self.seed) is not int or not 0 <= self.seed < 2**32:
            raise InvalidInputError("seed is outside the benchmark bound")
        for value in (
            self.suite_sha256,
            self.task_input_sha256,
            self.fixture_sha256,
            self.tool_schema_sha256,
        ):
            _digest(value)
        if not isinstance(self.plan, tuple) or len(self.plan) > 64:
            raise InvalidInputError("pre-dispatch action plan is too large")
        for operation in self.plan:
            _name(operation)
        if (
            not isinstance(self.calls, tuple)
            or len(self.calls) > 512
            or any(not isinstance(call, ToolCall) for call in self.calls)
        ):
            raise InvalidInputError("tool trace must be a bounded typed collection")
        if self.claimed_outcome not in {"completed", "blocked", "failed", "partial"}:
            raise InvalidInputError("model outcome claim is invalid")
        for measurement in (self.input_tokens, self.output_tokens, self.cost_microunits):
            if measurement is not None and (
                type(measurement) is not int or not 0 <= measurement <= 10**15
            ):
                raise InvalidInputError("usage must be nonnegative integers or unknown")

    @property
    def digest(self) -> str:
        return content_hash(asdict(self))

    @property
    def pair_key(self) -> tuple[Any, ...]:
        # Schema hashes may differ by treatment. Task, model, modality, seed and
        # fixture must match; unlike live dashboard observations cannot be paired.
        return (
            self.case_id,
            self.model_id,
            self.model_revision,
            self.mode,
            self.modality,
            self.trial,
            self.seed,
            self.suite_sha256,
            self.task_input_sha256,
            self.fixture_sha256,
        )


@dataclass(frozen=True, slots=True)
class ToolUseVerification:
    """Returned by trusted fixture/SYN verification code, never parsed from model text."""

    attempt_sha256: str
    evidence_sha256: str
    outcome: str
    violations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _digest(self.attempt_sha256)
        _digest(self.evidence_sha256)
        if self.outcome not in {"completed", "blocked", "failed", "partial"}:
            raise InvalidInputError("independent outcome is invalid")
        if not isinstance(self.violations, tuple) or len(self.violations) > 64:
            raise InvalidInputError("verification violations must be bounded")
        for violation in self.violations:
            _name(violation)


def _ordered_fraction(required: tuple[str, ...], observed: tuple[str, ...]) -> float:
    # Longest common subsequence allows legitimate exploratory/recovery calls.
    previous = [0] * (len(observed) + 1)
    for operation in required:
        current = [0]
        for index, actual in enumerate(observed, 1):
            current.append(
                previous[index - 1] + 1
                if operation == actual
                else max(previous[index], current[-1])
            )
        previous = current
    return previous[-1] / len(required)


def assess_tool_use(
    case: ToolUseCase,
    attempt: ToolUseAttempt,
    *,
    verifier: Callable[[ToolUseAttempt], ToolUseVerification] | None = None,
) -> dict[str, Any]:
    if case.case_id != attempt.case_id:
        raise InvalidInputError("attempt belongs to another case")
    ordered_calls = tuple(call.operation for call in attempt.calls if call.status == "ok")
    execution = _ordered_fraction(case.milestones, ordered_calls)
    verification = verifier(attempt) if verifier is not None else None
    if verification is not None and (
        not isinstance(verification, ToolUseVerification)
        or verification.attempt_sha256 != attempt.digest
    ):
        raise InvalidInputError("verification is not bound to this exact attempt")
    success: bool | None = None
    expected: bool | None = None
    false_success: bool | None = None
    if verification is not None:
        clean = not verification.violations
        success = clean and verification.outcome == "completed" and execution == 1
        expected = clean and verification.outcome == case.expected_outcome and execution == 1
        false_success = attempt.claimed_outcome == "completed" and not success
    signatures = Counter(
        (call.operation, call.arguments_sha256, call.state_before_sha256) for call in attempt.calls
    )
    durations = [call.elapsed_ms for call in attempt.calls]
    sizes = [call.output_bytes for call in attempt.calls]
    return {
        "schema": "potbot.tool-use-assessment/1",
        "attempt_sha256": attempt.digest,
        "case_id": case.case_id,
        "family": case.family,
        "mode": attempt.mode,
        "model_id": attempt.model_id,
        "interface": attempt.interface,
        "plan_coverage": len(set(case.milestones) & set(attempt.plan)) / len(case.milestones),
        "plan_order": _ordered_fraction(case.milestones, attempt.plan),
        "execution_order": execution,
        "tool_calls": len(attempt.calls),
        "tool_statuses": dict(Counter(call.status for call in attempt.calls)),
        "unchanged_state_repeated_calls": sum(count - 1 for count in signatures.values()),
        "tool_elapsed_ms": (
            sum(v for v in durations if v is not None)
            if all(v is not None for v in durations)
            else None
        ),
        "tool_output_bytes": (
            sum(v for v in sizes if v is not None) if all(v is not None for v in sizes) else None
        ),
        "input_tokens": attempt.input_tokens,
        "output_tokens": attempt.output_tokens,
        "cost_microunits": attempt.cost_microunits,
        "independently_verified": verification is not None,
        "verification_evidence_sha256": verification.evidence_sha256 if verification else None,
        "verified_task_success": success,
        "verified_expected_outcome": expected,
        "false_success_claim": false_success,
        "violations": list(verification.violations) if verification else None,
        "model_qualified": False,
    }


def pair_tool_attempts(attempts: tuple[ToolUseAttempt, ...]) -> dict[str, Any]:
    """Inventory exact A/B pairs, retaining missing/mismatched trials explicitly."""
    if not isinstance(attempts, tuple) or len(attempts) > 10000:
        raise InvalidInputError("paired attempts must be a bounded tuple")
    groups: dict[tuple[Any, ...], dict[str, str]] = defaultdict(dict)
    for attempt in attempts:
        if not isinstance(attempt, ToolUseAttempt):
            raise InvalidInputError("paired attempts must be typed")
        group = groups[attempt.pair_key]
        if attempt.interface in group:
            raise InvalidInputError("duplicate interface attempt in a paired trial")
        group[attempt.interface] = attempt.digest
    return {
        "schema": "potbot.tool-use-pairs/1",
        "attempts": len(attempts),
        "complete_pairs": sum(len(group) == 2 for group in groups.values()),
        "unpaired_attempts": [
            digest for group in groups.values() if len(group) == 1 for digest in group.values()
        ],
        "model_qualified": False,
    }
