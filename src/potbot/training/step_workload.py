"""Deterministic, dependency-free training for the advisory workload classifier."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.step_workload import (
    COUNTS,
    DIFFICULTIES,
    FLAGS,
    Workload,
    WorkloadAdvice,
)

SCHEMA = "potbot-step-workload-nb-v1"
ROLE_THRESHOLD = 0.60
DIFFICULTY_THRESHOLD = 0.70
MARGIN = 0.15


@dataclass(frozen=True, slots=True)
class Example:
    id: str
    family: str
    workload: Workload
    specialization: str
    difficulty: str


def read_examples(path: Path) -> tuple[list[Example], str]:
    raw = path.read_bytes()
    examples = []
    seen = set()
    unique_inputs = set()
    for line in raw.splitlines():
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {
            "id",
            "family",
            "operation",
            "facts",
            "specialization",
            "difficulty",
        }:
            raise InvalidInputError("Invalid corpus row")
        if any(type(row[key]) is not str or not row[key].strip() for key in ("id", "family")):
            raise InvalidInputError("Invalid corpus identity")
        if row["specialization"] not in MODEL_ROLES or row["difficulty"] not in DIFFICULTIES:
            raise InvalidInputError("Unknown corpus label")
        workload = Workload(row["operation"], row["facts"])
        identity = input_identity(workload)
        if row["id"] in seen or identity in unique_inputs:
            raise InvalidInputError("Duplicate corpus identity or input")
        seen.add(row["id"])
        unique_inputs.add(identity)
        examples.append(
            Example(row["id"], row["family"], workload, row["specialization"], row["difficulty"])
        )
    if not examples:
        raise InvalidInputError("Empty corpus")
    return examples, hashlib.sha256(raw).hexdigest()


def input_identity(workload: Workload) -> str:
    return json.dumps([workload.operation.casefold(), workload.facts], sort_keys=True)


def role_features(workload: Workload) -> list[str]:
    words = re.findall(r"[a-z0-9]+", workload.operation.casefold())
    return [*words, *(" ".join(pair) for pair in zip(words, words[1:], strict=False))]


def difficulty_features(workload: Workload) -> list[str]:
    features = []
    for key in COUNTS:
        value = int(workload.facts[key])
        bucket = str(value) if value < 4 else ("4-6" if value < 7 else "7+")
        features.append(f"{key}={bucket}")
    features.extend(f"{key}={int(workload.facts[key])}" for key in FLAGS)
    return features


def _fit(examples: list[Example], labels: tuple[str, ...], head: str) -> dict[str, Any]:
    counts: dict[str, Counter[str]] = {label: Counter() for label in labels}
    prior: Counter[str] = Counter()
    feature_fn = role_features if head == "specialization" else difficulty_features
    for example in examples:
        label = getattr(example, head)
        prior[label] += 1
        counts[label].update(feature_fn(example.workload))
    if set(prior) != set(labels):
        raise InvalidInputError("Training corpus must cover every label")
    vocab = sorted({word for count in counts.values() for word in count})
    return {
        "prior": dict(prior),
        "counts": {key: dict(value) for key, value in counts.items()},
        "vocab": vocab,
    }


def train(examples: list[Example], data_sha: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "training_sha256": data_sha,
        "training_ids": sorted(row.id for row in examples),
        "training_families": sorted({row.family for row in examples}),
        "training_inputs": sorted(
            hashlib.sha256(input_identity(row.workload).encode()).hexdigest() for row in examples
        ),
        "role": _fit(examples, MODEL_ROLES, "specialization"),
        "difficulty": _fit(examples, DIFFICULTIES, "difficulty"),
    }


def write_artifact(artifact: dict[str, Any], path: Path) -> str:
    raw = (json.dumps(artifact, sort_keys=True, separators=(",", ":")) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def load_artifact(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    artifact = json.loads(raw)
    if not isinstance(artifact, dict) or artifact.get("schema") != SCHEMA:
        raise InvalidInputError("Unknown workload model")
    return artifact, hashlib.sha256(raw).hexdigest()


def _score(head: dict[str, Any], features: list[str], threshold: float) -> tuple[str | None, float]:
    vocabulary = set(head["vocab"])
    matched = [feature for feature in features if feature in vocabulary]
    if not matched:
        return None, 0.0
    scores = {}
    for label, count in head["counts"].items():
        total = sum(count.values()) + len(vocabulary)
        score = math.log(head["prior"][label])
        score += sum(math.log((count.get(feature, 0) + 1) / total) for feature in matched)
        scores[label] = score
    best = max(scores.values())
    weights = {label: math.exp(score - best) for label, score in scores.items()}
    total_weight = sum(weights.values())
    ranked = sorted(
        ((weight / total_weight, label) for label, weight in weights.items()), reverse=True
    )
    confidence, label = ranked[0]
    if confidence < threshold or confidence - ranked[1][0] < MARGIN:
        return None, confidence
    return label, confidence


def predict(artifact: dict[str, Any], workload: Workload) -> WorkloadAdvice:
    role, role_confidence = _score(artifact["role"], role_features(workload), ROLE_THRESHOLD)
    difficulty, difficulty_confidence = _score(
        artifact["difficulty"], difficulty_features(workload), DIFFICULTY_THRESHOLD
    )
    return WorkloadAdvice(role, difficulty, role_confidence, difficulty_confidence)
