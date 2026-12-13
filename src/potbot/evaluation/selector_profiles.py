"""Paired development prompts for measuring the effect of worker history."""

from collections.abc import Sequence
from dataclasses import replace

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    ModelTarget,
    Observation,
    RoleCase,
    RoutingTargets,
    _hash_text,
    prompt_for_case,
    rubric_score,
)
from potbot.evaluation.selector_trial import selector_packet


def profile_packets(
    question: RoleCase,
    workers: Sequence[ModelTarget],
    history: Sequence[RoleCase],
    answers: Sequence[Observation],
) -> tuple[RoleCase, RoleCase]:
    """Return control and treatment, differing only by prior results.

    Accept one retained generic answer per worker on each prior development
    question of this difficulty. Never expose answers or qualify a route.
    """
    difficulty = (question.context or {}).get("difficulty", "standard")
    RoutingTargets().target(difficulty)
    cases = {c.id: c for c in history}
    panel = {m.id: m for m in workers}
    if (
        question.split != "development"
        or not cases
        or len(cases) != len(history)
        or len(panel) != len(workers)
        or question.id in cases
        or len({c.task.strip() for c in (*history, question)}) != len(history) + 1
        or any(
            c.split != "development"
            or c.role != question.role
            or (c.context or {}).get("difficulty", "standard") != difficulty
            or c.grader == "json_shape"
            for c in history
        )
        or any(question.role not in m.roles for m in workers)
    ):
        raise InvalidInputError("Use distinct development questions of one role and difficulty")
    prior: dict[str, dict[str, int]] = {name: {} for name in panel}
    for row in answers:
        worker = panel.get(row.model_id)
        case = cases.get(row.case_id)
        if (
            worker is None
            or case is None
            or row.case_id in prior[row.model_id]
            or (row.model, row.revision, row.tier, row.backend)
            != (worker.model, worker.revision, worker.tier, worker.backend)
            or row.status != "completed"
            or row.returned_model != row.model
            or row.model_identity != "matched"
            or row.variant != "generic"
            or row.role != question.role
            or row.split != "development"
            or row.grader != case.grader
            or row.input_sha256 != case.input_digest
            or row.prompt_sha256 != prompt_for_case(row.model, case, "generic").identity
            or row.response is None
            or row.output_sha256 != _hash_text(row.response)
            or row.score != rubric_score(case, row.response, variant="generic")
        ):
            raise InvalidInputError("Unverified worker history")
        prior[row.model_id][row.case_id] = int(row.score)
    if any(set(group) != set(cases) for group in prior.values()):
        raise InvalidInputError("Incomplete worker history")
    control = selector_packet(question, [(m.id, m.model, m.tier) for m in workers])
    context = dict(control.context or {})
    context["prior_results"] = {
        "difficulty": difficulty,
        "questions_per_worker": len(history),
        "correct_answers": {key: sum(group.values()) for key, group in prior.items()},
    }
    return control, replace(control, context=context)
