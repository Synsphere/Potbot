"""Counterbalance every decision's choices without changing its gold operation."""

from __future__ import annotations

import copy
import hashlib
import random
from collections import Counter
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleSuite


def counterbalance_suite(document: dict[str, Any]) -> dict[str, Any]:
    """Present each source case once at every choice position.

    The initial permutation depends on case identity, never its gold label.
    Cyclic rotations then put every option in every position exactly once.
    ``task_group`` retains the independent-case identity for aggregation.
    """
    suite = RoleSuite.from_dict(document)
    cases = []
    for case in suite.cases:
        context = case.context or {}
        options = context.get("allowed_operations")
        if (
            not isinstance(options, list)
            or not 2 <= len(options) <= 8
            or any(not isinstance(value, str) for value in options)
            or len(set(options)) != len(options)
        ):
            raise InvalidInputError("Counterbalancing requires distinct bounded choices")
        if case.expected.get("next_operation") not in options:
            raise InvalidInputError("Gold operation must remain an existing choice")
        order = list(options)
        seed = hashlib.sha256((suite.id + ":" + case.id).encode()).digest()
        random.Random(seed).shuffle(order)
        original = next(row for row in document["cases"] if row["id"] == case.id)
        for rotation in range(len(order)):
            row = copy.deepcopy(original)
            row["id"] = case.id + f"-order-{rotation + 1}"
            row["context"]["allowed_operations"] = order[rotation:] + order[:rotation]
            row["context"]["task_group"] = case.id
            row["context"]["input_profile"] = f"choice-order-{rotation + 1}"
            cases.append(row)
    balanced = {
        "schema_version": 1,
        "id": suite.id.removesuffix("-v1") + "-balanced-v2",
        "cases": cases,
    }
    RoleSuite.from_dict(balanced)
    return balanced


def choice_position_audit(document: dict[str, Any]) -> dict[str, Any]:
    """Controller-side audit; never include this gold-label record in prompts."""
    suite = RoleSuite.from_dict(document)
    counts: Counter[int] = Counter()
    groups: dict[str, list[int]] = {}
    widths: dict[str, int] = {}
    for case in suite.cases:
        context = case.context or {}
        position = context["allowed_operations"].index(case.expected["next_operation"])
        counts[position] += 1
        group = context.get("task_group", case.id)
        groups.setdefault(group, []).append(position)
        widths[group] = len(context["allowed_operations"])
    return {
        "presentations": len(suite.cases),
        "independent_cases": len(groups),
        "gold_position_counts": dict(sorted(counts.items())),
        "every_case_covers_each_position": all(
            sorted(values) == list(range(widths[key])) for key, values in groups.items()
        ),
        "best_constant_position_accuracy": max(counts.values()) / len(suite.cases),
    }
