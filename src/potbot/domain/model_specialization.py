"""Explicit workload grants for automatic selection, separate from credentials."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError

BASE_ROLES = ("reasoning", "coding")
SPECIALIST_ROLES = (
    "evaluation",
    "research",
    "extraction",
    "planning",
    "steering",
    "tool_selection",
    "classification",
    "adjudication",
    "synthesis",
)
MODEL_ROLES = (*BASE_ROLES, *SPECIALIST_ROLES)

NODE_SPECIALIZATION = {
    "hypothesis_generator": "reasoning",
    "critic": "evaluation",
    "investigator": "research",
    "steering_evaluator": "steering",
    "synthesizer": "synthesis",
}


def virtual_model(role: str) -> str:
    return "potbot" if role == "reasoning" else "potbot-" + role.replace("_", "-")


def virtual_role(model: str) -> str | None:
    return next((role for role in MODEL_ROLES if virtual_model(role) == model), None)


def node_roles(node_role: str) -> tuple[str, ...]:
    """Permit the explicit specialist role, plus old reviewed reasoning policies."""
    specialization = NODE_SPECIALIZATION.get(node_role)
    if specialization is None:
        return ()
    return ("reasoning",) if specialization == "reasoning" else (specialization, "reasoning")


_DIFFICULTIES = {
    "auto": "auto",
    "easy": "simple",
    "simple": "simple",
    "medium": "standard",
    "standard": "standard",
    "difficult": "complex",
    "hard": "complex",
    "complex": "complex",
}


@dataclass(frozen=True, slots=True)
class ModelRequirement:
    """A requirement scoped to one step, never a permission or a model identity."""

    specialization: str | None = None
    difficulty: str = "auto"

    def __post_init__(self) -> None:
        if self.specialization is not None and self.specialization not in MODEL_ROLES:
            raise InvalidInputError("Unknown step specialization")
        if not isinstance(self.difficulty, str) or self.difficulty not in _DIFFICULTIES:
            raise InvalidInputError("Unknown step difficulty")
        object.__setattr__(self, "difficulty", _DIFFICULTIES[self.difficulty])

    @classmethod
    def parse(cls, value: object) -> ModelRequirement:
        if not isinstance(value, dict) or not set(value) <= {"specialization", "difficulty"}:
            raise InvalidInputError("A step model requirement contains unsupported fields")
        role = value.get("specialization")
        if role == "auto":
            role = None
        if role is not None and not isinstance(role, str):
            raise InvalidInputError("Step specialization must be text")
        return cls(role, value.get("difficulty", "auto"))

    def resolved(self, default_specialization: str) -> ModelRequirement:
        return ModelRequirement(self.specialization or default_specialization, self.difficulty)

    def to_dict(self) -> dict[str, Any]:
        return {"specialization": self.specialization, "difficulty": self.difficulty}


def stage_requirement(stage: dict[str, Any]) -> ModelRequirement | None:
    if "model_requirement" not in stage:
        return None
    defaults = node_roles(stage["role"])
    if not defaults:
        raise InvalidInputError("Unknown reasoning stage")
    return ModelRequirement.parse(stage["model_requirement"]).resolved(defaults[0])


def stage_specializations(stage: dict[str, Any]) -> tuple[str, ...]:
    required = stage_requirement(stage)
    if required is not None:
        assert required.specialization is not None
        return (required.specialization,)
    return node_roles(stage["role"])
