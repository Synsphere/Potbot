"""Pair the ordinary checked synthesis recipes on one frozen set of typed facts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.models.prompt_compiler import (
    CHECKED_STEP_FEEDBACK,
    CompiledPrompt,
    PromptVariant,
    compile_reasoning_prompt,
)
from potbot.models.reasoning_fact_check import fact_check
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import ModelTarget, Observation, RoleCase, RoleSuite

BenchmarkVariant = PromptVariant | Literal["checked_baseline", "checked_feedback"]
CHECKED_ARMS = ("checked_baseline", "checked_feedback")
BENCHMARK_VARIANTS = ("generic", "family", "model_role", *CHECKED_ARMS)
FACT_GRADER = "checked_facts_v1"
CHECKED_TRANSPORT = "loopback-checked-schema-v1"
_ATOMIC_KIND = "verify_workflow_output"
_TASKS = {
    "counts": "Count the observations for each declared label.",
    "minimum_cost": "Choose a lowest-cost record that meets the minimum capacity.",
}


def development_suite(value: object) -> dict[str, Any]:
    """Project an owned graded step into a fact-only development replay."""
    check = fact_check(value)
    identity = content_hash(check)
    return {
        "schema_version": 1,
        "id": f"checked-synthesis-{identity}",
        "cases": [
            {
                "id": identity,
                "role": "synthesis",
                "task": _TASKS[check["kind"]],
                "context": {"atomic_kind": _ATOMIC_KIND, "answer_check": check},
                "split": "development",
                "grader": FACT_GRADER,
                "expected": None,
            }
        ],
    }


def case_facts(case: RoleCase) -> dict[str, Any]:
    context = case.context
    if (
        case.role != "synthesis"
        or case.grader != FACT_GRADER
        or case.expected is not None
        or not isinstance(context, dict)
        or set(context) != {"atomic_kind", "answer_check"}
        or context["atomic_kind"] != _ATOMIC_KIND
    ):
        raise InvalidInputError("Checked synthesis requires frozen facts and the fact grader")
    return fact_check(context["answer_check"])


def check_matrix(suite: RoleSuite, models: Sequence[ModelTarget], variants: Sequence[str]) -> bool:
    checked = any(case.grader == FACT_GRADER for case in suite.cases)
    if not checked and not set(CHECKED_ARMS).intersection(variants):
        return False
    if (
        len(variants) != 2
        or set(variants) != set(CHECKED_ARMS)
        or any(model.backend != "loopback_openai" for model in models)
    ):
        raise InvalidInputError("Compare both checked prompts on local schema-capable targets")
    identities = {content_hash(case_facts(case)) for case in suite.cases}
    if len(identities) != len(suite.cases):
        raise InvalidInputError("Repeated frozen facts cannot count as separate checked cases")
    return True


@dataclass(frozen=True, slots=True)
class CheckedPrompt(CompiledPrompt):
    output_spec: ReasoningOutputSpec


def compile_checked(model: str, case: RoleCase, arm: str) -> CheckedPrompt:
    if arm not in CHECKED_ARMS:
        raise InvalidInputError("A checked case requires its structured baseline or feedback cue")
    check = case_facts(case)
    context: dict[str, Any] = {"answer_check": check}
    if arm == "checked_feedback":
        context["checked_step_focus"] = check["kind"]
    prompt = compile_reasoning_prompt(
        model=model,
        role="synthesizer",
        task=case.task,
        context=context,
        variant=cast(PromptVariant, ROLE_SCHEMA_VARIANT),
        output_contract="json_object_v1",
        context_profile=CHECKED_STEP_FEEDBACK,
    )
    return CheckedPrompt(
        prompt.role,
        prompt.model,
        prompt.system,
        prompt.user,
        prompt.profile,
        prompt.prompt_version,
        prompt.identity,
        ReasoningOutputSpec.from_context("synthesizer", context),
    )


def paired_results(
    suite: RoleSuite,
    models: list[ModelTarget],
    repeat: int,
    rows: dict[tuple[str, str, str, int], Observation],
) -> list[dict[str, Any]]:
    """Read only regraded cells; count repeat pairs separately from distinct cases."""
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for case in suite.cases:
        for model in models:
            if case.role in model.roles:
                groups[(model.id, case.split, case_facts(case)["kind"])].append(case.id)
    result = []
    for (model_id, split, kind), cases in sorted(groups.items()):
        outcomes = {"both_pass": 0, "both_fail": 0, "cue_wins": 0, "cue_regressions": 0}
        completed: dict[str, list[Observation]] = {arm: [] for arm in CHECKED_ARMS}
        for case_id in cases:
            for trial in range(1, repeat + 1):
                baseline, cue = (rows.get((model_id, case_id, arm, trial)) for arm in CHECKED_ARMS)
                if not all(
                    row and row.status == "completed" and row.model_identity == "matched"
                    for row in (baseline, cue)
                ):
                    continue
                assert baseline is not None and cue is not None
                completed[CHECKED_ARMS[0]].append(baseline)
                completed[CHECKED_ARMS[1]].append(cue)
                if baseline.score == cue.score:
                    outcome = "both_pass" if cue.score == 1 else "both_fail"
                else:
                    outcome = "cue_wins" if cue.score == 1 else "cue_regressions"
                outcomes[outcome] += 1
        count = sum(outcomes.values())
        arm_results = {}
        for arm, observations in completed.items():
            metrics = {}
            for key in ("input_tokens", "output_tokens", "elapsed_ms"):
                values = [getattr(row, key) for row in observations]
                metrics[key] = sum(values) if values and None not in values else None
            arm_results[arm] = {"passed": sum(row.score == 1 for row in observations), **metrics}
        result.append(
            {
                "model_id": model_id,
                "split": split,
                "check_kind": kind,
                "distinct_cases": len(cases),
                "planned_pairs": len(cases) * repeat,
                "complete_pairs": count,
                "unresolved_pairs": len(cases) * repeat - count,
                **outcomes,
                "paired_accuracy_delta": (outcomes["cue_wins"] - outcomes["cue_regressions"])
                / count
                if count
                else None,
                "complete_pair_arms": arm_results,
            }
        )
    return result
