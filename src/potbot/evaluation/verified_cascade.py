"""Bounded, smallest-first development trials on pinned local coding models.

Run one batch per model. A trusted deterministic verifier receives only the
candidate text for its bound input. Benchmark labels are for auditing the
verifier after the decision. No output is executed or applied by this runner.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from time import perf_counter_ns
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    Observation,
    RoleCase,
    observe_case,
)
from potbot.models.prompt_compiler import CompiledPrompt

_TIERS = ("micro", "small", "large")


def run_verified_cascade(
    *,
    workers: Sequence[ModelTarget],
    cases: Sequence[RoleCase],
    verifiers: Mapping[str, Callable[[str], bool]],
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    record: Callable[[Observation], None],
    max_calls: int,
    integer_inputs: Collection[str] = (),
    parameter_counts: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Escalate rejected answers once per larger model, abstaining on exhaustion.

    Tiers determine the order by default. For a panel with shared tiers, supply
    positive, distinct parameter counts keyed by worker ID before dispatch.
    Counts must agree with the broad tier order.

    Bind verifiers and optional 0..256 integer constraints to RoleCase.input_digest
    before dispatch. Never infer the response format from an answer key. A negative check
    or a truncated reply is a rejection. Stop on ambiguous transport, identity,
    accounting or verifier errors. Keep the raw observation sink private.
    """
    panel = tuple(workers)
    pending = list(cases)
    checks = dict(verifiers)
    numeric = frozenset(integer_inputs)
    if (
        not pending
        or not 2 <= len(panel) <= 4
        or len({m.id for m in panel}) != len(panel)
        or len({m.model for m in panel}) != len(panel)
        or len({m.revision for m in panel}) != len(panel)
        or any(
            m.backend != "loopback_ollama_v1" or "coding" not in m.roles or m.tier not in _TIERS
            for m in panel
        )
        or any(
            c.role != "coding" or c.split != "development" or c.grader != "exact_text"
            for c in pending
        )
        or len({c.id for c in pending}) != len(pending)
        or len({c.input_digest for c in pending}) != len(pending)
        or set(checks) != {c.input_digest for c in pending}
        or not numeric.issubset(checks)
        or not all(callable(f) for f in (generate, record, *checks.values()))
        or type(max_calls) is not int
        or not len(panel) * len(pending) <= max_calls <= 10000
    ):
        raise InvalidInputError("Expected distinct local models, verified cases and a call budget")

    if parameter_counts is None:
        if len({m.tier for m in panel}) != len(panel):
            raise InvalidInputError("Workers sharing a tier need explicit parameter counts")
        ordered = sorted(panel, key=lambda m: _TIERS.index(m.tier))
    else:
        counts = dict(parameter_counts)
        if (
            set(counts) != {m.id for m in panel}
            or any(type(n) is not int or n <= 0 for n in counts.values())
            or len(set(counts.values())) != len(panel)
        ):
            raise InvalidInputError("Expected a distinct positive size for each worker")
        ordered = sorted(panel, key=lambda m: counts[m.id])
        tiers = [_TIERS.index(m.tier) for m in ordered]
        if tiers != sorted(tiers):
            raise InvalidInputError("Parameter counts disagree with model tiers")

    accepted: dict[str, str] = {}
    attempts: list[dict[str, Any]] = []
    for worker in ordered:
        rejected = []
        for case in pending:
            row = observe_case(
                model=worker,
                case=case,
                variant="integer_repair_v1" if case.input_digest in numeric else "generic",
                trial=1,
                generate=generate,
                retain_response=True,
            )
            record(row)
            if (
                row.status != "completed"
                or row.model_identity != "matched"
                or row.response is None
                or row.generation_origin not in {"ollama-native-v1-stop", "ollama-native-v1-length"}
                or any(
                    type(v) is not int or v < 0
                    for v in (row.elapsed_ms, row.input_tokens, row.output_tokens)
                )
            ):
                raise InvalidInputError("Unresolved cascade attempt, dispatch stopped")
            start = perf_counter_ns()
            truncated = row.generation_origin == "ollama-native-v1-length"
            passed = False if truncated else checks[row.input_sha256](row.response)
            check_ns = perf_counter_ns() - start
            if type(passed) is not bool:
                raise InvalidInputError("Verifier did not return a decision")
            if passed:
                accepted[case.id] = worker.id
            else:
                rejected.append(case)
            attempts.append(
                dict(
                    case_id=case.id,
                    worker=worker.id,
                    variant=row.variant,
                    accepted=passed,
                    truncated=truncated,
                    correct=row.score == 1,
                    tokens=(row.input_tokens or 0) + (row.output_tokens or 0),
                    call_ms=row.elapsed_ms,
                    check_ns=check_ns,
                )
            )
        pending = rejected
        if not pending:
            break
    return dict(
        development_only=True,
        automatically_promoted=False,
        order=[m.id for m in ordered],
        parameter_counts=counts if parameter_counts is not None else None,
        accepted=accepted,
        abstained=[case.id for case in pending],
        attempts=attempts,
        escalations=len(attempts) - len(cases),
        correct=sum(a["accepted"] and a["correct"] for a in attempts),
        false_accepts=sum(a["accepted"] and not a["correct"] for a in attempts),
        false_rejects=sum(not a["accepted"] and a["correct"] for a in attempts),
        tokens=sum(a["tokens"] for a in attempts),
        call_ms=sum(a["call_ms"] for a in attempts),
        check_ns=sum(a["check_ns"] for a in attempts),
    )
