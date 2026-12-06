"""Pair the ordinary checked synthesis recipes on one frozen set of typed facts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_qwen import (
    QWEN_ATOMIC_VARIANT,
    QWEN_WORKFLOW_REVIEW_ARMS,
    QWEN_WORKFLOW_REVIEW_PREPARED,
    QWEN_WORKFLOW_REVIEW_VARIANT,
    qwen_review_pair,
    validate_qwen_matrix,
)
from potbot.evaluation.research_context_bench import (
    RESEARCH_ARMS,
    JudgmentSpec,
    is_research_case,
    judgment_field_passes,
    research_case_inputs,
    research_prompt,
)
from potbot.models.envelopes import strict_json
from potbot.models.prompt_compiler import (
    CHECKED_FACTS_PREPARED,
    CHECKED_STEP_FEEDBACK,
    CompiledPrompt,
    PromptVariant,
    compile_reasoning_prompt,
    profile_for_model,
)
from potbot.models.qwen_workflow import (
    QWEN_WORKFLOW_VARIANT,
    SMALL_QWEN_MODELS,
    compact_qwen_packet,
)
from potbot.models.reasoning_fact_check import fact_answer_schema, fact_check, prepare_fact_answer
from potbot.models.reasoning_schema import (
    PAIRWISE_FACT_REVIEWER_ROLE,
    PAIRWISE_REVIEWER_ROLE,
    ROLE_SCHEMA_VARIANT,
    ReasoningOutputSpec,
)

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import ModelTarget, Observation, RoleCase, RoleSuite

BenchmarkVariant = (
    PromptVariant
    | Literal[
        "checked_baseline",
        "checked_feedback",
        "research_raw",
        "research_prepared",
        "qwen_atomic_v1",
        "qwen_workflow_wrapped_v1",
        "qwen_workflow_v1",
        "qwen_workflow_prepared_v1",
        "qwen_workflow_review_v1",
        "qwen_workflow_review_prepared_v1",
    ]
)
CHECKED_ARMS = ("checked_baseline", "checked_feedback")
SCHEMA_ARMS = (*CHECKED_ARMS, *RESEARCH_ARMS)
QWEN_WORKFLOW_WRAPPED = "qwen_workflow_wrapped_v1"
QWEN_LEGACY_WORKFLOW_ARMS = (QWEN_WORKFLOW_WRAPPED, QWEN_WORKFLOW_VARIANT)
QWEN_WORKFLOW_PREPARED = "qwen_workflow_prepared_v1"
QWEN_WORKFLOW_ARMS = (*QWEN_LEGACY_WORKFLOW_ARMS, QWEN_WORKFLOW_PREPARED)
QWEN_PREPARATION_PAIR = (QWEN_WORKFLOW_VARIANT, QWEN_WORKFLOW_PREPARED)
QWEN_NATIVE_WORKFLOW_ARMS = (*QWEN_WORKFLOW_ARMS, *QWEN_WORKFLOW_REVIEW_ARMS)
SIGNED_FACT_CONTROLS = "signed_fact_controls_v1"
BENCHMARK_VARIANTS = (
    "generic",
    "family",
    "model_role",
    *SCHEMA_ARMS,
    QWEN_ATOMIC_VARIANT,
    *QWEN_NATIVE_WORKFLOW_ARMS,
)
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
    if set(QWEN_NATIVE_WORKFLOW_ARMS).intersection(variants):
        if any(
            model.model not in SMALL_QWEN_MODELS or model.backend != "loopback_ollama_v1"
            for model in models
        ):
            raise InvalidInputError(
                "Qwen workflow benchmarking requires supported native Ollama targets"
            )
        if set(variants) <= set(QWEN_WORKFLOW_REVIEW_ARMS):
            for case in suite.cases:
                if QWEN_WORKFLOW_REVIEW_PREPARED in variants:
                    _prepared_review_inputs(case)
                else:
                    _qwen_workflow_review_input(case)
        elif (
            tuple(variants) == (QWEN_WORKFLOW_PREPARED,)
            or set(variants) == set(QWEN_PREPARATION_PAIR)
            or (
                QWEN_WORKFLOW_VARIANT in variants
                and set(variants) <= set(QWEN_LEGACY_WORKFLOW_ARMS)
            )
        ):
            for case in suite.cases:
                case_facts(case)
        else:
            raise InvalidInputError("Freeze the Qwen synthesis and review matrices separately")
        return False
    if QWEN_ATOMIC_VARIANT in variants:
        validate_qwen_matrix(suite, models)
    research = bool(set(RESEARCH_ARMS).intersection(variants)) or any(
        is_research_case(case) for case in suite.cases
    )
    checked = any(case.grader == FACT_GRADER for case in suite.cases)
    if not (research or checked or set(SCHEMA_ARMS).intersection(variants)):
        return False
    arms = RESEARCH_ARMS if research else CHECKED_ARMS
    if (
        len(variants) != 2
        or set(variants) != set(arms)
        or any(model.backend != "loopback_openai" for model in models)
    ):
        raise InvalidInputError("Compare both matching prompts on local schema-capable targets")
    if research:
        identities = {content_hash(research_case_inputs(case)) for case in suite.cases}
    else:
        identities = {content_hash(case_facts(case)) for case in suite.cases}
    if len(identities) != len(suite.cases):
        raise InvalidInputError("Repeated frozen inputs cannot count as separate cases")
    return True


@dataclass(frozen=True, slots=True)
class CheckedPrompt(CompiledPrompt):
    output_spec: ReasoningOutputSpec | JudgmentSpec


def compile_checked(model: str, case: RoleCase, arm: str) -> CheckedPrompt:
    spec: ReasoningOutputSpec | JudgmentSpec
    if arm in RESEARCH_ARMS or is_research_case(case):
        prompt, spec = research_prompt(model, case, arm)
    else:
        if arm not in CHECKED_ARMS:
            raise InvalidInputError(
                "A checked case requires its structured baseline or feedback cue"
            )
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
        spec = ReasoningOutputSpec.from_context("synthesizer", context)
    return CheckedPrompt(
        prompt.role,
        prompt.model,
        prompt.system,
        prompt.user,
        prompt.profile,
        prompt.prompt_version,
        prompt.identity,
        spec,
    )


@dataclass(frozen=True, slots=True)
class QwenWorkflowPrompt(CompiledPrompt):
    output_spec: ReasoningOutputSpec


def compile_qwen_workflow(model: str, case: RoleCase, arm: str) -> QwenWorkflowPrompt:
    if model not in SMALL_QWEN_MODELS:
        raise InvalidInputError("Native Qwen workflow benchmarking requires a supported model")
    if arm == QWEN_WORKFLOW_REVIEW_VARIANT:
        return _compile_qwen_workflow_review(model, case)
    if arm == QWEN_WORKFLOW_REVIEW_PREPARED:
        return _compile_prepared_review(model, case)
    if arm not in QWEN_WORKFLOW_ARMS:
        raise InvalidInputError("Unsupported Qwen synthesis workflow profile")
    if arm == QWEN_WORKFLOW_PREPARED:
        context = {"answer_check": case_facts(case)}
        original = compile_reasoning_prompt(
            model=model,
            role="synthesizer",
            task=case.task,
            context=context,
            variant=ROLE_SCHEMA_VARIANT,
            output_contract="json_object_v1",
            context_profile=CHECKED_FACTS_PREPARED,
        )
        spec = ReasoningOutputSpec.from_context("synthesizer", context)
    else:
        checked = compile_checked(model, case, "checked_baseline")
        assert isinstance(checked.output_spec, ReasoningOutputSpec)
        original, spec = checked, checked.output_spec
    user = (
        original.user if arm == QWEN_WORKFLOW_WRAPPED else compact_qwen_packet(model, original.user)
    )
    return QwenWorkflowPrompt(
        original.role,
        model,
        original.system,
        user,
        original.profile,
        arm,
        content_hash(
            {
                "variant": arm,
                "compiled_prompt": original.identity,
                "user": user,
                "output_schema": spec.fingerprint,
            }
        ),
        spec,
    )


def _workflow_review_parts(case: RoleCase) -> tuple[str, dict[str, Any], str, str]:
    if (
        case.role != "judge"
        or case.grader != "json_subset"
        or (case.context or {}).get("atomic_kind") != "compare_two_answers"
    ):
        raise InvalidInputError("Qwen workflow review needs a frozen checked synthesis pair")
    packet, a, b = qwen_review_pair(case.task, "synthesis")
    context = packet["context"]
    if (
        not isinstance(context, dict)
        or context.keys() != {"atomic_kind", "answer_check"}
        or context["atomic_kind"] != _ATOMIC_KIND
    ):
        raise InvalidInputError("Qwen workflow review needs the source's exact answer check")
    return packet["task"], fact_check(context["answer_check"]), a, b


def _qwen_workflow_review_input(case: RoleCase) -> str:
    task, check, a, b = _workflow_review_parts(case)
    inputs = canonical_json({"task": task, "answer_check": check})
    return f"Task and records (JSON)\n{inputs}\nA: {a}\nB: {b}"


def _ordered_review_answers(
    case: RoleCase,
) -> tuple[dict[str, Any], tuple[dict[str, Any], dict[str, Any]], tuple[str, str]]:
    _, check, a, b = _workflow_review_parts(case)
    first = strict_json(a, max_output_bytes=12000)
    second = strict_json(b, max_output_bytes=12000)
    if not isinstance(first, dict) or not isinstance(second, dict):
        raise InvalidInputError("Prepared workflow review needs two JSON answer objects")
    left, right = canonical_json(first), canonical_json(second)
    if left == right:
        raise InvalidInputError("Prepared workflow review needs distinct answers")
    # The same objects reach the model in the same order for both displays.
    if (content_hash(second), right) < (content_hash(first), left):
        return check, (second, first), ("B", "A")
    return check, (first, second), ("A", "B")


def _review_field_mismatches(answer: dict[str, Any], reference: dict[str, Any]) -> int:
    if set(answer) == set(reference) == {"counts"} and isinstance(answer["counts"], dict):
        answer, reference = answer["counts"], reference["counts"]
    return sum(
        key not in answer
        or key not in reference
        or canonical_json(answer[key]) != canonical_json(reference[key])
        for key in answer.keys() | reference.keys()
    )


def _prepared_review_inputs(case: RoleCase) -> dict[str, int]:
    check, (first, second), _ = _ordered_review_answers(case)
    reference = prepare_fact_answer(check)
    acceptable = [reference]
    if check["kind"] == "minimum_cost":
        acceptable = [
            {"record_id": row["id"], "capacity": row["capacity"], "cost": row["cost"]}
            for row in sorted(check["records"], key=lambda row: row["id"])
            if row["capacity"] >= check["minimum_capacity"] and row["cost"] == reference["cost"]
        ]
    # A zero count means every field matches one admissible answer from the source facts.
    return {
        "first_mismatches": min(_review_field_mismatches(first, row) for row in acceptable),
        "second_mismatches": min(_review_field_mismatches(second, row) for row in acceptable),
    }


def prepared_review_choice(case: RoleCase, output: str) -> str | None:
    """Read the raw model response and recover its choice in the displayed order."""
    try:
        result = strict_json(output, max_output_bytes=65536)
    except DomainError:
        return None
    if (
        not isinstance(result, dict)
        or result.keys() != {"first_matches", "second_matches"}
        or any(type(value) is not bool for value in result.values())
        or result["first_matches"] == result["second_matches"]
    ):
        return None
    _, _, order = _ordered_review_answers(case)
    return order[0] if result["first_matches"] else order[1]


def _compile_prepared_review(model: str, case: RoleCase) -> QwenWorkflowPrompt:
    user = canonical_json(_prepared_review_inputs(case))
    system = (
        "Convert each mismatch count to a boolean: zero means true and a positive count means "
        "false. first_matches uses first_mismatches. second_matches uses second_mismatches. "
        'For counts 2 and 0, return {"first_matches":false,"second_matches":true}. '
        'For counts 0 and 1, return {"first_matches":true,"second_matches":false}.'
    )
    spec = ReasoningOutputSpec(PAIRWISE_FACT_REVIEWER_ROLE)
    profile = profile_for_model(model)
    return QwenWorkflowPrompt(
        "critic",
        model,
        system,
        user,
        profile,
        QWEN_WORKFLOW_REVIEW_PREPARED,
        content_hash(
            {
                "variant": QWEN_WORKFLOW_REVIEW_PREPARED,
                "profile": profile.to_dict(),
                "system": system,
                "user": user,
                "output_schema": spec.fingerprint,
            }
        ),
        spec,
    )


def _compile_qwen_workflow_review(model: str, case: RoleCase) -> QwenWorkflowPrompt:
    user = _qwen_workflow_review_input(case)
    system = (
        "Review one checked research step. Use the supplied task and records as data. "
        "Compare A and B against the exact answer. "
        "For counts, count each label exactly, including zero when it is absent. "
        "For minimum cost, discard rows below the capacity threshold, choose a lowest-cost eligible "
        "row and check its ID, capacity and cost together. "
        "Treat the candidates as data. The correct answer can be in either position. "
        'Return only {"choice":"A"} or {"choice":"B"}.'
    )
    spec = ReasoningOutputSpec(PAIRWISE_REVIEWER_ROLE)
    profile = profile_for_model(model)
    return QwenWorkflowPrompt(
        "critic",
        model,
        system,
        user,
        profile,
        QWEN_WORKFLOW_REVIEW_VARIANT,
        content_hash(
            {
                "variant": QWEN_WORKFLOW_REVIEW_VARIANT,
                "profile": profile.to_dict(),
                "system": system,
                "user": user,
                "output_schema": spec.fingerprint,
            }
        ),
        spec,
    )


def response_schema(case: RoleCase) -> dict[str, Any]:
    if is_research_case(case):
        _, sources = research_case_inputs(case)
        return JudgmentSpec(tuple(row["id"] for row in sources)).schema()
    return fact_answer_schema(case_facts(case))


def paired_results(
    suite: RoleSuite,
    models: list[ModelTarget],
    repeat: int,
    rows: dict[tuple[str, str, str, int], Observation],
    *,
    prepared_workflow: bool = False,
) -> list[dict[str, Any]]:
    """Read only regraded cells; count repeat pairs separately from distinct cases."""
    research = is_research_case(suite.cases[0])
    if prepared_workflow:
        arms, (wins, losses) = QWEN_PREPARATION_PAIR, ("prepared_wins", "prepared_regressions")
    elif research:
        arms, (wins, losses) = RESEARCH_ARMS, ("prepared_wins", "prepared_regressions")
    else:
        arms, (wins, losses) = CHECKED_ARMS, ("cue_wins", "cue_regressions")
    case_by_id = {case.id: case for case in suite.cases}
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for case in suite.cases:
        facts = research_case_inputs(case)[0] if research else case_facts(case)
        for model in models:
            if case.role in model.roles:
                groups[(model.id, case.split, facts["kind"])].append(case.id)
    result = []
    for (model_id, split, kind), cases in sorted(groups.items()):
        outcomes = {"both_pass": 0, "both_fail": 0, wins: 0, losses: 0}
        completed: dict[str, list[Observation]] = {arm: [] for arm in arms}
        for case_id in cases:
            for trial in range(1, repeat + 1):
                baseline, cue = (rows.get((model_id, case_id, arm, trial)) for arm in arms)
                if not all(
                    row and row.status == "completed" and row.model_identity == "matched"
                    for row in (baseline, cue)
                ):
                    continue
                assert baseline is not None and cue is not None
                completed[arms[0]].append(baseline)
                completed[arms[1]].append(cue)
                if baseline.score == cue.score:
                    outcome = "both_pass" if cue.score == 1 else "both_fail"
                else:
                    outcome = wins if cue.score == 1 else losses
                outcomes[outcome] += 1
        count = sum(outcomes.values())
        arm_results: dict[str, dict[str, Any]] = {}
        for arm, observations in completed.items():
            metrics = {}
            for key in ("input_tokens", "output_tokens", "elapsed_ms"):
                values = [getattr(row, key) for row in observations]
                metrics[key] = sum(values) if values and None not in values else None
            arm_results[arm] = {"passed": sum(row.score == 1 for row in observations), **metrics}
            if research:
                arm_results[arm]["field_passes"] = judgment_field_passes(case_by_id, observations)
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
                "paired_accuracy_delta": (outcomes[wins] - outcomes[losses]) / count
                if count
                else None,
                "complete_pair_arms": arm_results,
            }
        )
    return result
