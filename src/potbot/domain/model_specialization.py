"""Explicit workload grants for automatic selection, separate from credentials."""

from __future__ import annotations

BASE_ROLES = ("reasoning", "coding")
SPECIALIST_ROLES = (
    "evaluation",
    "research",
    "extraction",
    "planning",
    "steering",
    "tool_selection",
    "classification",
)
MODEL_ROLES = (*BASE_ROLES, *SPECIALIST_ROLES)

NODE_SPECIALIZATION = {
    "hypothesis_generator": "reasoning",
    "critic": "evaluation",
    "investigator": "research",
    "steering_evaluator": "steering",
    "synthesizer": "reasoning",
}


def virtual_model(role: str) -> str:
    return "potbot" if role == "reasoning" else "potbot-" + role.replace("_", "-")


def virtual_role(model: str) -> str | None:
    return next((role for role in MODEL_ROLES if virtual_model(role) == model), None)
