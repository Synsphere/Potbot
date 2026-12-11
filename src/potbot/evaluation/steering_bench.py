"""Public steering-timing cases and deterministic quality/latency measurements."""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoleCase, RoleSuite
from potbot.evaluation.balanced_choices import counterbalance_suite

LABELS = ("intervene", "queue")
POLICY = (
    "Classify a new authenticated user message during an active task. "
    "Intervene means notify or gate the active controller now because continuing its "
    "current unit or dispatching its imminent next action would violate the message: "
    "cancellation, replacement, a changed applicable constraint, a concrete current "
    "error, an imminent deadline, or an imminent harmful side effect. It does not "
    "authorize killing an in-flight atomic mutation. Queue means retain the request "
    "and handle it at a safe later checkpoint because the current bounded unit can "
    "continue without violating it. Queued constraints must apply before any affected "
    "future action, and queued tasks must not be dropped. Urgent wording alone does "
    "not override an explicit request to wait. A calm correction can require intervention."
)


def build_suite(catalog: dict[str, Any]) -> dict[str, Any]:
    if catalog.get("schema_version") != 1 or catalog.get("id") != "steering-triage-v1":
        raise InvalidInputError("Unknown steering benchmark catalogue")
    cases = []
    seen = set()
    for pair in catalog.get("pairs", []):
        if len(pair["cases"]) != 2 or {item["expected"] for item in pair["cases"]} != set(LABELS):
            raise InvalidInputError("Each steering pair needs both timing outcomes")
        for item in pair["cases"]:
            public = {"scenario": item["context"], "steering_input": item["message"]}
            identity = "ST-" + content_hash(public)[:16]
            if identity in seen or not 1 <= len(item["message"]) <= 2000:
                raise InvalidInputError("Duplicate or unbounded steering input")
            seen.add(identity)
            cases.append(
                {
                    "id": identity,
                    "role": "steering_timing",
                    "task": "Classify whether this message requires intervention or queueing.",
                    "grader": "json_subset",
                    "expected": {"next_operation": item["expected"]},
                    "split": "development",
                    "context": {
                        **public,
                        "pair_id": pair["id"],
                        "category": pair["category"],
                        "allowed_operations": list(LABELS),
                    },
                }
            )
    if len(cases) != 48:
        raise InvalidInputError("The first steering benchmark requires 24 counterfactual pairs")
    return counterbalance_suite({"schema_version": 1, "id": catalog["id"], "cases": cases})


def messages_for_case(case: RoleCase) -> list[dict[str, str]]:
    context = case.context or {}
    order = context["allowed_operations"]
    definitions = {
        "intervene": "gate or update the active controller now",
        "queue": "retain for a safe later checkpoint; keep the current unit running",
    }
    labels = "\n".join(label + ": " + definitions[label] for label in order)
    return [
        {
            "role": "system",
            "content": POLICY
            + "\n"
            + labels
            + '\nReturn exactly one JSON object with only "next_operation" and one listed value. No explanation.',
        },
        {
            "role": "user",
            "content": json.dumps(
                {"context": context["scenario"], "new_user_message": context["steering_input"]},
                ensure_ascii=False,
                sort_keys=True,
            ),
        },
    ]


def response_schema(case: RoleCase) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "steering_timing",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "next_operation": {
                        "type": "string",
                        "enum": list((case.context or {})["allowed_operations"]),
                    }
                },
                "required": ["next_operation"],
                "additionalProperties": False,
            },
        },
    }


def parse_prediction(raw: str) -> str | None:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate response key")
            result[key] = value
        return result

    if not isinstance(raw, str) or len(raw) > 2048:
        return None
    try:
        result = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, TypeError):
        return None
    if not isinstance(result, dict) or set(result) != {"next_operation"}:
        return None
    value = result["next_operation"]
    return value if isinstance(value, str) and value in LABELS else None


def _latencies(values: list[float]) -> dict[str, float | None]:
    ordered = sorted(values)
    return {
        "p50_ms": statistics.median(ordered) if ordered else None,
        "p95_ms": ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)] if ordered else None,
        "max_ms": max(ordered) if ordered else None,
    }


def summarise(suite: RoleSuite, observations: list[dict[str, Any]]) -> dict[str, Any]:
    cases = {case.id: case for case in suite.cases}
    confusion: Counter[tuple[str, str]] = Counter()
    invalid: Counter[str] = Counter()
    latency = defaultdict(list)
    groups = defaultdict(list)
    pairs = defaultdict(list)
    seen = set()
    deadlines: Counter[int] = Counter()
    for row in observations:
        case = cases[row["case_id"]]
        cell = (case.id, row["trial"])
        if cell in seen:
            raise InvalidInputError("Duplicate steering observation")
        if type(row["trial"]) is not int or row["trial"] not in (1, 2):
            raise InvalidInputError("Steering trial must match the two-trial plan")
        seen.add(cell)
        elapsed = row["elapsed_ms"]
        if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
            raise InvalidInputError("Steering latency must be observed and nonnegative")
        gold = case.expected["next_operation"]
        prediction = parse_prediction(row["raw"])
        correct = prediction == gold
        if prediction is None:
            invalid[gold] += 1
        else:
            confusion[(gold, prediction)] += 1
        latency[gold].append(elapsed)
        latency["all"].append(elapsed)
        context = case.context
        if context is None:
            raise InvalidInputError("Steering cases require their paired context")
        groups[context["task_group"]].append(correct)
        pairs[context["pair_id"]].append(correct)
        for bound in (1000, 2000, 5000):
            deadlines[bound] += int(gold == "intervene" and correct and elapsed <= bound)
    urgent = len(latency["intervene"])
    queued = len(latency["queue"])
    true_positive = confusion[("intervene", "intervene")]
    false_positive = confusion[("queue", "intervene")]
    precision = (
        true_positive / (true_positive + false_positive) if true_positive + false_positive else None
    )
    recall = true_positive / urgent if urgent else None
    return {
        "observations": len(observations),
        "strict_correct": sum(sum(values) for values in groups.values()),
        "invalid_responses": sum(invalid.values()),
        "invalid_by_gold": dict(invalid),
        "urgent_cases_observed": urgent,
        "queued_cases_observed": queued,
        "true_urgent": true_positive,
        "missed_urgent": urgent - true_positive,
        "false_interruptions": false_positive,
        "urgent_recall": recall,
        "urgent_precision": precision,
        "false_interruption_rate": false_positive / queued if queued else None,
        "urgent_f1": 2 * precision * recall / (precision + recall) if precision and recall else 0.0,
        "urgent_recall_within_ms": {
            str(bound): deadlines[bound] / urgent if urgent else None
            for bound in (1000, 2000, 5000)
        },
        "latency": {key: _latencies(values) for key, values in latency.items()},
        "all_presentations_correct": sum(
            len(values) == 4 and all(values) for values in groups.values()
        ),
        "complete_original_cases": sum(len(values) == 4 for values in groups.values()),
        "counterfactual_pairs_all_correct": sum(
            len(values) == 8 and all(values) for values in pairs.values()
        ),
        "complete_counterfactual_pairs": sum(len(values) == 8 for values in pairs.values()),
        "production_qualified": False,
        "scope": "48 public development cases; two label orders and two trials. Timing is measured end to end, not time to first token. Classification does not execute a cancellation or change a production router.",
    }
