"""Grounded hypothesis and critique cases using the normal Home output contracts."""

from __future__ import annotations

import random
import re
from typing import Any, Literal

from potbot.controller.reasoning_result_contracts import validate_reasoning_output
from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.models.prompt_compiler import EVIDENCE_FIRST_BRANCHES, compile_reasoning_prompt
from potbot.models.qwen_workflow import compact_qwen_packet
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec
from potbot.models.research_step import RESEARCH_FACTS

HomeStageRole = Literal["hypothesis_generator", "critic"]
ROLES: tuple[HomeStageRole, ...] = ("hypothesis_generator", "critic")
PROFILE = "grounded_checked_research_v1"
_REF = re.compile(r"\bR[A-Z][0-9]{2}\b")


def stage_cases(*, seed: int, count: int, prepared: bool = False) -> list[dict[str, Any]]:
    """Make balanced factual cases, with positional and single-branch controls."""
    if not 1 <= count <= 100:
        raise InvalidInputError("Stage benchmark needs one to 100 distinct source cases")
    rng = random.Random(seed)
    cases = []
    for index in range(count):
        scope = rng.choice(
            ("reading-room", "record store", "catalogue", "archive", "equipment pool")
        )
        refs = [
            f"R{rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{n:02}" for n in rng.sample(range(10, 98), 3)
        ]
        expected = refs[index % 3]
        other_a, other_b = [ref for ref in refs if ref != expected]
        # Cross task families with critique controls instead of tying branch order to a family.
        if (index + index // 4) % 2 == 0:
            limit = rng.randint(12, 31)
            capacity, cost = limit + rng.randint(2, 7), rng.randint(35, 67)
            by_ref = {
                expected: {"id": expected, "capacity": capacity, "cost": cost},
                other_a: {"id": other_a, "capacity": limit - 1, "cost": cost - 5},
                other_b: {"id": other_b, "capacity": capacity + 1, "cost": cost + 7},
            }
            records = [by_ref[ref] for ref in refs]
            task = (
                f"Investigate which {scope} plan has the lowest cost among records "
                f"with capacity of at least {limit}. Work from the frozen observations."
            )
            evidence = {"records": records, "minimum_capacity": limit}
            tagged = {"kind": "minimum_cost", **evidence}
            values = [capacity, cost]
            field_text = "record ID, capacity and cost"
            fields = ("capacity", "cost")
        else:
            amber = rng.randint(4, 9)
            azure = rng.randint(2, 3)
            observed = ["amber"] * amber + ["azure"] * azure
            rng.shuffle(observed)
            by_ref = {
                expected: {"id": expected, "amber": amber, "azure": azure},
                other_a: {"id": other_a, "amber": amber + 1, "azure": azure - 1},
                other_b: {"id": other_b, "amber": azure, "azure": amber},
            }
            records = [by_ref[ref] for ref in refs]
            task = (
                f"Investigate which proposed {scope} tally matches the frozen observations "
                "for amber and azure. Work from the recorded values."
            )
            evidence = {"observations": observed, "proposed_tallies": records}
            tagged = {"kind": "counts", "labels": ["amber", "azure"], "values": observed}
            values = [amber, azure]
            field_text = "record ID and both counts"
            fields = ("amber", "azure")
        constraints = [
            f"For hypotheses propose exactly one supported record, giving its {field_text}. "
            "Leave assumptions and questions empty.",
            "For critiques keep a branch only if its record satisfies the task, "
            "and prune or reject contradictory branches. Give a short reason for each.",
        ]
        branch_refs = (
            [expected]
            if index % 4 == 0
            else [other_a]
            if index % 4 == 1
            else [expected, other_b]
            if index % 4 == 2
            else [other_b, expected]
        )
        branches = [
            {
                "node_id": f"hypothesis-{i}",
                "hypothesis": (
                    f"Record {ref} is supported with {fields[0]} {by_ref[ref][fields[0]]} "
                    f"and {fields[1]} {by_ref[ref][fields[1]]}."
                ),
                "assumptions": [],
                "questions": [],
            }
            for i, ref in enumerate(branch_refs, 1)
        ]
        proposals = [{k: v for k, v in branch.items() if k != "node_id"} for branch in branches]
        role_context = {
            "hypothesis_generator": {},
            "critic": {
                "branches": branches,
                "stage_outputs": [content_hash({"hypotheses": proposals})],
            },
        }
        # Both prompt arms receive the same observations. Task-directed labels and
        # controller-prepared facts are available through the ordinary Home compiler.
        sources = [evidence]
        if prepared:
            sources.insert(0, {"schema": RESEARCH_FACTS, "facts": tagged})
        base = {"task": task, "evidence": sources, "constraints": constraints}
        case = {
            "case_id": content_hash(base),
            "facts": base,
            "contexts": role_context,
            "reference": {
                "record": expected,
                "values": values,
                "fields": fields,
                "keep": [
                    branch["node_id"]
                    for branch, ref in zip(branches, branch_refs, strict=True)
                    if ref == expected
                ],
            },
        }
        cases.append(case)
    if len({case["case_id"] for case in cases}) != count:
        raise InvalidInputError("The stage benchmark generated duplicate task inputs")
    return cases


def benchmark_input(
    model: str,
    role: HomeStageRole,
    case: dict[str, Any],
    *,
    ollama_layout: bool,
    evidence_first: bool = False,
) -> tuple[str, str, ReasoningOutputSpec, str]:
    """Compile the exact Home role and provider output contract for a frozen case."""
    context = case["contexts"][role]
    facts = case["facts"]
    prompt = compile_reasoning_prompt(
        model=model,
        role=role,
        variant=ROLE_SCHEMA_VARIANT,
        output_contract="json_object_v1",
        task=facts["task"],
        evidence=tuple(facts["evidence"]),
        constraints=tuple(facts["constraints"]),
        context=context,
        context_profile=EVIDENCE_FIRST_BRANCHES if evidence_first else None,
    )
    user = compact_qwen_packet(model, prompt.user) if ollama_layout else prompt.user
    spec = ReasoningOutputSpec.from_context(role, context)
    wire = content_hash({"system": prompt.system, "user": user, "schema": spec.fingerprint})
    return prompt.system, user, spec, wire


def grade_stage(role: str, case: dict[str, Any], output: str) -> dict[str, bool]:
    """Check literal role validity, then whether the claims match the frozen evidence."""
    if role not in ROLES:
        raise InvalidInputError("The stage benchmark only covers hypotheses and critique")
    try:
        answer = validate_reasoning_output(role, output, case["contexts"][role])
    except DomainError:
        return {"contract_passed": False, "grounded_passed": False}
    reference = case["reference"]
    if role == "hypothesis_generator":
        grounded = False
        if len(answer) == 1:
            hypothesis = answer[0]
            text = hypothesis["hypothesis"]
            fields = reference.get("fields")
            if fields is None:
                # Initial pilot receipts used the two original frozen case shapes.
                source = case["facts"]["evidence"][-1]
                fields = (
                    ("capacity", "cost") if "minimum_capacity" in source else ("amber", "azure")
                )
            reported = [
                re.findall(
                    rf'\b{re.escape(field)}\b(?:\s+(?:of|is))?[\s:="]*(\d+)\b(?![.,]\d)',
                    text,
                    re.IGNORECASE,
                )
                for field in fields
            ]
            grounded = (
                set(_REF.findall(text)) == {reference["record"]}
                and reported == [[str(value)] for value in reference["values"]]
                and not hypothesis["assumptions"]
                and not hypothesis["questions"]
            )
    else:
        keep = {key for key, verdict in answer.items() if verdict["recommendation"] == "keep"}
        grounded = keep == set(reference["keep"])
    return {"contract_passed": True, "grounded_passed": grounded}


def stage_plan(
    *, seed: int, count: int, targets: list[dict[str, Any]], prepared: bool = False
) -> dict[str, Any]:
    """Freeze role cases and target identities before any model requests."""
    cases = stage_cases(seed=seed, count=count, prepared=prepared)
    payload = {
        "schema": "potbot.home-stage-benchmark/1",
        "profile": PROFILE,
        "roles": ROLES,
        "cases": cases,
        "targets": targets,
        "seed": seed,
    }
    return {**payload, "plan_sha256": content_hash(payload)}
