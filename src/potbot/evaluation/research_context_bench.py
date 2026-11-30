"""A paired research-context comparison with one hidden judgment and source rubric."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError
from potbot.models.prompt_compiler import CompiledPrompt, compile_reasoning_prompt
from potbot.models.reasoning_fact_check import fact_records
from potbot.models.research_step import RESEARCH_FACTS

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import Observation, RoleCase

RESEARCH_ARMS = ("research_raw", "research_prepared")
RESEARCH_GRADER = "json_subset_payload"
_STATUSES = ("supported", "contradicted", "insufficient")
JUDGMENT_CONTRACT = (
    "Return one JSON object with judgment and source_id. Use supported when a supplied "
    "excerpt establishes the claim, contradicted when it explicitly rules it out, or "
    "insufficient when the evidence cannot decide it. Cite the decisive excerpt ID. "
    "For insufficient use source_id none. Use only the supplied records and excerpts."
)


def is_research_case(case: RoleCase) -> bool:
    ctx = case.context or {}
    return (
        case.role == "synthesis"
        and case.grader == RESEARCH_GRADER
        and ctx.get("atomic_kind") == "verify_workflow_output"
        and {"research_facts", "sources"} <= ctx.keys()
        and isinstance(case.expected, dict)
        and {"judgment", "source_id"} <= case.expected.keys()
    )


def research_case_inputs(case: RoleCase) -> tuple[dict[str, Any], list[dict[str, str]]]:
    ctx = case.context or {}
    if (
        case.role != "synthesis"
        or case.grader != RESEARCH_GRADER
        or set(ctx) != {"atomic_kind", "research_facts", "sources"}
        or ctx["atomic_kind"] != "verify_workflow_output"
    ):
        raise InvalidInputError(
            "Research comparisons require one synthesis step and its source rubric"
        )
    facts = fact_records(ctx["research_facts"])
    sources = ctx["sources"]
    if not isinstance(sources, list) or not 1 <= len(sources) <= 16:
        raise InvalidInputError("Supply one to sixteen bounded research excerpts")
    ids: set[str] = set()
    for source in sources:
        if not isinstance(source, dict) or set(source) != {"id", "quote"}:
            raise InvalidInputError("A research excerpt requires an ID and literal quote")
        key, quote = source["id"], source["quote"]
        if (
            not isinstance(key, str)
            or not key.isascii()
            or not key.isalnum()
            or len(key) > 32
            or key == "none"
            or key in ids
            or not isinstance(quote, str)
            or not quote.strip()
            or len(quote.encode("utf-8")) > 2048
        ):
            raise InvalidInputError("Research excerpt identity or quote is invalid")
        ids.add(key)
    expected = case.expected
    if (
        not isinstance(expected, dict)
        or set(expected) != {"judgment", "source_id"}
        or expected["judgment"] not in _STATUSES
        or not isinstance(expected["source_id"], str)
        or (
            expected["source_id"] != "none"
            if expected["judgment"] == "insufficient"
            else expected["source_id"] not in ids
        )
    ):
        raise InvalidInputError("The judgment rubric requires a valid status and citation")
    return facts, sources


@dataclass(frozen=True, slots=True)
class JudgmentSpec:
    source_ids: tuple[str, ...]
    name = "research_source_judgment_v1"

    def schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "judgment": {"type": "string", "enum": list(_STATUSES)},
                "source_id": {"type": "string", "enum": [*self.source_ids, "none"]},
            },
            "required": ["judgment", "source_id"],
            "additionalProperties": False,
        }


def research_prompt(model: str, case: RoleCase, arm: str) -> tuple[CompiledPrompt, JudgmentSpec]:
    if arm not in RESEARCH_ARMS:
        raise InvalidInputError("A research case requires a raw or prepared context arm")
    facts, sources = research_case_inputs(case)
    record: dict[str, Any] = {"facts": facts}
    if arm == "research_prepared":
        record["schema"] = RESEARCH_FACTS
    prompt = compile_reasoning_prompt(
        model=model,
        role="synthesizer",
        task=case.task,
        constraints=(JUDGMENT_CONTRACT,),
        evidence=(record, *sources),
    )
    return prompt, JudgmentSpec(tuple(source["id"] for source in sources))


def judgment_field_passes(cases: dict[str, RoleCase], rows: list[Observation]) -> dict[str, int]:
    """Diagnose a fully measured pair with the same parser and subset rubric."""
    from potbot.evaluation.agentic_model_bench import rubric_score

    counts = {"judgment": 0, "source_id": 0}
    for row in rows:
        case = cases[row.case_id]
        assert row.response is not None
        for field in counts:
            component = replace(case, expected={field: case.expected[field]})
            counts[field] += int(rubric_score(component, row.response))
    return counts
