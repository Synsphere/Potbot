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


RESEARCH_SUBJECTS = "research_subjects_v1"
RESEARCH_EXCERPT = "potbot-research-excerpt/v1"


def subject_evidence(records: tuple[dict[str, Any], ...]) -> list[dict[str, Any]]:
    """Index named subjects without removing untagged sources, ties or contrary excerpts."""
    prepared = []
    focuses: list[list[str]] = []
    for record in records:
        item = prepare_research_evidence(record)
        if record.get("schema") == RESEARCH_FACTS:
            facts = item["facts"]
            if facts["kind"] == "counts":
                counts = facts["counts"]
                high = max(counts.values())
                subjects = [label for label, n in counts.items() if high > 0 and n == high]
                facts["most_frequent_labels"] = subjects
            else:
                subjects = facts["lowest_cost_ids"]
            focuses.append(subjects)
        prepared.append(item)
    source_ids: set[str] = set()
    for index, record in enumerate(records):
        if record.get("schema") != RESEARCH_EXCERPT:
            continue
        if (
            set(record) != {"schema", "id", "subjects", "quote"}
            or not isinstance(record["id"], str)
            or not 1 <= len(record["id"]) <= 64
            or not record["id"].isprintable()
            or not isinstance(record["quote"], str)
            or not record["quote"].strip()
            or len(record["quote"].encode("utf-8")) > 2048
        ):
            raise InvalidInputError(
                "A subject-tagged excerpt needs its ID and bounded literal quote"
            )
        if record["id"] in source_ids:
            raise InvalidInputError("Subject-tagged excerpts require distinct source IDs")
        source_ids.add(record["id"])
        names = record["subjects"]
        if (
            not isinstance(names, list)
            or not 1 <= len(names) <= 32
            or any(
                not isinstance(n, str)
                or not n.strip()
                or n != n.strip()
                or len(n) > 64
                or not n.isprintable()
                for n in names
            )
            or len(set(names)) != len(names)
        ):
            raise InvalidInputError("Excerpt subjects must be distinct bounded literal IDs")
        item = {k: record[k] for k in ("id", "subjects", "quote")}
        if len(focuses) == 1:
            item["matching_subjects"] = [n for n in names if n in focuses[0]]
        prepared[index] = item
    return prepared
