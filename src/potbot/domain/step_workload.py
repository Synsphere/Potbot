"""Strict advisory inputs for step workload classification (not authorization)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import MODEL_ROLES, ModelRequirement

DIFFICULTIES = ("simple", "standard", "complex")
COUNTS = ("evidence_count", "dependency_count", "constraint_count", "branch_count")
FLAGS = ("conflict", "uncertainty", "external_action")
FACTS = (*COUNTS, *FLAGS)


@dataclass(frozen=True, slots=True)
class Workload:
    operation: str
    facts: dict[str, int | bool]

    def __post_init__(self) -> None:
        if type(self.operation) is not str or not 1 <= len(self.operation.strip()) <= 512:
            raise InvalidInputError("Operation must be concise semantic text")
        if not isinstance(self.facts, dict) or set(self.facts) != set(FACTS):
            raise InvalidInputError("Workload facts must match the exact schema")
        for key in COUNTS:
            value = self.facts[key]
            if type(value) is not int or not 0 <= value <= 1024:
                raise InvalidInputError("Invalid workload count")
        for key in FLAGS:
            if type(self.facts[key]) is not bool:
                raise InvalidInputError("Invalid workload flag")
        object.__setattr__(self, "operation", self.operation.strip())
        object.__setattr__(self, "facts", dict(self.facts))

    @classmethod
    def parse(cls, value: object) -> Workload:
        if not isinstance(value, dict) or set(value) != {"operation", "facts"}:
            raise InvalidInputError("Unexpected workload fields")
        return cls(value["operation"], value["facts"])


@dataclass(frozen=True, slots=True)
class WorkloadAdvice:
    specialization: str | None
    difficulty: str | None
    role_confidence: float
    difficulty_confidence: float

    def __post_init__(self) -> None:
        if self.specialization is not None and self.specialization not in MODEL_ROLES:
            raise InvalidInputError("Unknown advisory role")
        if self.difficulty is not None and self.difficulty not in DIFFICULTIES:
            raise InvalidInputError("Unknown advisory difficulty")
        for value in (self.role_confidence, self.difficulty_confidence):
            if type(value) not in (int, float) or not 0 <= value <= 1:
                raise InvalidInputError("Invalid advisory confidence")


def resolve_advice(
    requested: ModelRequirement,
    allowed_roles: tuple[str, ...],
    advice: WorkloadAdvice,
    *,
    qualified: bool = False,
) -> ModelRequirement | None:
    """Respect explicit fields, abstain on ambiguity; never widen node scope.

    This is a pure resolver, not a qualification check or route/permission grant.
    Unqualified advice cannot resolve an unspecified field.
    """
    if not allowed_roles or any(role not in MODEL_ROLES for role in allowed_roles):
        raise InvalidInputError("Unknown or empty node contract")
    explicit = requested.specialization
    if explicit is not None and explicit not in allowed_roles:
        raise InvalidInputError("Explicit requirement outside node contract")
    role = explicit or (advice.specialization if qualified else None)
    difficulty = requested.difficulty
    if difficulty == "auto":
        difficulty = advice.difficulty if qualified else None
    if role not in allowed_roles or difficulty is None:
        return None
    return ModelRequirement(role, difficulty)


def workload_input(workload: Workload) -> dict[str, Any]:
    """Project only the semantic operation and typed facts, never a payload."""
    return {"operation": workload.operation, "facts": dict(workload.facts)}
