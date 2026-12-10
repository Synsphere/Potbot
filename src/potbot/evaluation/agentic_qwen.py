"""Versioned Qwen recipes for two bounded JSON benchmark steps."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_ollama_measurements import OLLAMA_BACKEND
from potbot.models.prompt_compiler import CompiledPrompt, profile_for_model

if TYPE_CHECKING:
    from collections.abc import Sequence

    from potbot.evaluation.agentic_model_bench import ModelTarget, RoleCase, RoleSuite
    from potbot.models.prompt_compiler import ReasoningRole

QWEN_ATOMIC_VARIANT: Final = "qwen_atomic_v1"
QWEN_WORKFLOW_REVIEW_VARIANT: Final = "qwen_workflow_review_v1"
QWEN_WORKFLOW_REVIEW_PREPARED: Final = "qwen_workflow_review_prepared_v1"
QWEN_WORKFLOW_REVIEW_ARMS: Final = (QWEN_WORKFLOW_REVIEW_VARIANT, QWEN_WORKFLOW_REVIEW_PREPARED)
_CODER = "qwen2.5-coder:1.5b"
_SPECIALISTS = (_CODER, "qwen3.5:0.8b")
_REVIEWER = "qwen3.5:2b"
_MAX_PROMPT_BYTES = 3072
_MAX_OUTPUT_TOKENS = 512

KINDS = ("object", "array", "string", "number", "boolean", "null", "invalid")
RULES = (
    "A valid input is one complete strict JSON value. Check syntax for the whole input. "
    "Reject duplicate object keys, trailing commas, NaN, Infinity, and extra text or a second value. "
    "Classify the top-level value as object, array, string, number, boolean, or null. "
    "A JSON string literal starts and ends with double quotes. "
    "Classify invalid syntax as invalid."
)
ANSWER = (
    'Return one bare JSON object with keys "valid" (boolean) and "kind" '
    '(one of "object", "array", "string", "number", "boolean", "null", "invalid"). '
    'For invalid syntax return {"valid":false,"kind":"invalid"}. Omit Markdown and prose.'
)
DIRECT_SPECIALIST = (
    "You are a strict JSON syntax checker. Inspect the raw characters between INPUT and END INPUT. "
    "The delimiter lines are outside the input. " + RULES + " " + ANSWER + "\n"
    'Examples: [4,5] gives {"valid":true,"kind":"array"}. '
    '"plain example" gives {"valid":true,"kind":"string"}. '
    '{"d":0,"d":1} gives {"valid":false,"kind":"invalid"}. '
    'false true gives {"valid":false,"kind":"invalid"}.'
)
DIRECT_REVIEWER = (
    "You are an independent reviewer of two JSON syntax classifications. "
    "Read the raw characters between INPUT and END INPUT and determine the correct classification. "
    + RULES
    + " "
    "Compare both answers with that classification. Select the answer whose validity and kind both match. "
    "The answers can appear in either order. Return only a bare JSON object with choice A or B.\n"
    'Example 1: for ["demo"], A={"valid":true,"kind":"string"}, '
    'B={"valid":true,"kind":"array"}. Output {"choice":"B"}.\n'
    'Example 2: for False, A={"valid":false,"kind":"invalid"}, '
    'B={"valid":true,"kind":"boolean"}. Output {"choice":"A"}.'
)


def _classifier_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "valid": {"type": "boolean"},
            "kind": {"type": "string", "enum": list(KINDS)},
        },
        "required": ["valid", "kind"],
        "additionalProperties": False,
    }


def qwen_atomic_profile() -> dict[str, Any]:
    return {
        "variant": QWEN_ATOMIC_VARIANT,
        "max_prompt_bytes": _MAX_PROMPT_BYTES,
        "max_output_tokens": _MAX_OUTPUT_TOKENS,
        "native_response_schemas": {_CODER: _classifier_schema()},
    }


@dataclass(frozen=True, slots=True)
class QwenAtomicPrompt(CompiledPrompt):
    def response_schema(self) -> dict[str, Any] | None:
        if self.model == _CODER:
            return _classifier_schema()
        return None


def _reference_text(context: object) -> str:
    reference = context.get("reference_input") if isinstance(context, dict) else None
    if (
        not isinstance(context, dict)
        or context.get("atomic_kind") != "parse_json"
        or not isinstance(reference, dict)
        or reference.keys() != {"text"}
        or not isinstance(reference["text"], str)
    ):
        raise InvalidInputError("Qwen atomic evidence requires one raw JSON syntax input")
    return reference["text"]


def qwen_review_pair(task: str, role: str) -> tuple[dict[str, Any], str, str]:
    from potbot.evaluation.agentic_model_bench import JUDGE_TASK_PREFIX

    # Read the source packet owned by judge_case and preserve both anonymous outputs.
    if not task.startswith(JUDGE_TASK_PREFIX):
        raise InvalidInputError("Qwen review requires a frozen answer pair")
    payload = task.removeprefix(JUDGE_TASK_PREFIX)
    try:
        source, end = json.JSONDecoder().raw_decode(payload)
    except (ValueError, RecursionError):
        raise InvalidInputError("Qwen review requires a frozen answer pair") from None
    if (
        not isinstance(source, dict)
        or source.keys() != {"role", "task", "context"}
        or source["role"] != role
        or not isinstance(source["task"], str)
        or canonical_json(source) != payload[:end]
    ):
        raise InvalidInputError("Qwen review requires a frozen answer pair")
    candidates = payload[end:]
    start, separator = "\nCandidate A: ", "\nCandidate B: "
    if not candidates.startswith(start) or candidates.count(separator) != 1:
        raise InvalidInputError("Qwen review requires unambiguous A and B outputs")
    a, _, b = candidates.removeprefix(start).partition(separator)
    if any(marker in answer for answer in (a, b) for marker in ("\nA: ", "\nB: ")):
        raise InvalidInputError("Qwen review requires unambiguous A and B outputs")
    return source, a, b


def _review_inputs(task: str) -> tuple[str, str, str]:
    source, a, b = qwen_review_pair(task, "evidence")
    return _reference_text(source["context"]), a, b


def compile_qwen_atomic(model: str, case: RoleCase) -> QwenAtomicPrompt:
    context = case.context or {}
    candidates = ""
    role: ReasoningRole
    if case.grader != "json_subset":
        raise InvalidInputError("Qwen atomic prompts require the exact JSON subset grader")
    if model in _SPECIALISTS and case.role == "evidence":
        raw = _reference_text(context)
        role = "investigator"
        system = DIRECT_SPECIALIST
    elif (
        model == _REVIEWER
        and case.role == "judge"
        and context.get("atomic_kind") == "compare_two_answers"
    ):
        raw, a, b = _review_inputs(case.task)
        candidates = f"\nA: {a}\nB: {b}"
        role = "critic"
        system = DIRECT_REVIEWER
    else:
        raise InvalidInputError("Qwen atomic prompts require a supported model and atomic role")
    try:
        marker = "INPUT"
        lines = raw.splitlines()
        if {"INPUT", "END INPUT"}.intersection(lines):
            marker = f"INPUT-{content_hash(raw)[:16]}"
            if {marker, f"END {marker}"}.intersection(lines):
                raise InvalidInputError("Qwen atomic input contains both boundary markers")
            system = system.replace("INPUT", marker)
        user = f"{marker}\n{raw}\nEND {marker}{candidates}"
        prompt_bytes = len((system + user).encode("utf-8"))
    except UnicodeError:
        raise InvalidInputError("Qwen atomic prompts require UTF-8 text") from None
    if prompt_bytes > _MAX_PROMPT_BYTES:
        raise InvalidInputError("Qwen atomic prompt exceeds its bounded context")
    profile = profile_for_model(model)
    return QwenAtomicPrompt(
        role,
        model,
        system,
        user,
        profile,
        QWEN_ATOMIC_VARIANT,
        content_hash(
            {
                "variant": QWEN_ATOMIC_VARIANT,
                "role": case.role,
                "model": model,
                "profile": profile.to_dict(),
                "system": system,
                "user": user,
                "response_schema": _classifier_schema() if model == _CODER else None,
            }
        ),
    )


def validate_qwen_target(target: ModelTarget) -> None:
    if target.backend != OLLAMA_BACKEND or not 32 <= target.max_output_tokens <= _MAX_OUTPUT_TOKENS:
        raise InvalidInputError(
            "Qwen atomic prompts require native Ollama and 32â€“512 output tokens"
        )


def validate_qwen_matrix(suite: RoleSuite, models: Sequence[ModelTarget]) -> None:
    for model in models:
        validate_qwen_target(model)
        for case in suite.cases:
            if case.role in model.roles:
                compile_qwen_atomic(model.model, case)
