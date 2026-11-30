"""Prepare the numerical part of a research step from its frozen observations."""

from __future__ import annotations

from collections import Counter
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.models.reasoning_fact_check import fact_records

RESEARCH_FACTS = "potbot-research-facts/v1"


def prepare_research_evidence(record: dict[str, Any]) -> dict[str, Any]:
    """Project only a tagged record. Sibling sources and their provenance pass through."""
    if record.get("schema") != RESEARCH_FACTS:
        return record
    if set(record) != {"schema", "facts"}:
        raise InvalidInputError("A research facts record accepts only its frozen facts")
    facts = fact_records(record["facts"])
    if facts["kind"] == "counts":
        counts = Counter(facts["values"])
        return {
            "facts": {
                "kind": "counts",
                "counts": {label: counts[label] for label in facts["labels"]},
            }
        }
    threshold = facts["minimum_capacity"]
    eligible = [row for row in facts["records"] if row["capacity"] >= threshold]
    lowest = min((row["cost"] for row in eligible), default=None)
    return {
        "facts": {
            "kind": "minimum_cost",
            "minimum_capacity": threshold,
            "eligible_records": eligible,
            "lowest_cost_ids": [row["id"] for row in eligible if row["cost"] == lowest],
        }
    }
