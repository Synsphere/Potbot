"""Independent synthetic diagnostic benchmark. No live route or promotion."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.step_workload import DIFFICULTIES
from potbot.training.step_workload import (
    Example,
    input_identity,
    load_artifact,
    predict,
    read_examples,
    train,
    write_artifact,
)

TARGETS = {"simple": 0.99, "standard": 0.95, "complex": 0.90}
MINIMUMS = {"simple": 563, "standard": 110, "complex": 53}


def wilson(correct: int, total: int) -> float:
    if not total:
        return 0.0
    z = 1.96
    p = correct / total
    return (
        p + z * z / (2 * total) - z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    ) / (1 + z * z / total)


def evaluate(artifact: dict[str, Any], rows: list[Example]) -> dict[str, Any]:
    identities = {hashlib.sha256(input_identity(row.workload).encode()).hexdigest() for row in rows}
    if (
        {row.id for row in rows} & set(artifact["training_ids"])
        or {row.family for row in rows} & set(artifact["training_families"])
        or identities & set(artifact["training_inputs"])
    ):
        raise InvalidInputError("Training and diagnostic holdout overlap")
    result = {}
    total_exact = 0
    for tier in DIFFICULTIES:
        selected = [row for row in rows if row.difficulty == tier]
        accepted = exact = under = wrong_role = 0
        family_outcomes: dict[str, list[bool]] = {}
        for row in selected:
            prediction = predict(artifact, row.workload)
            is_accepted = (
                prediction.specialization is not None and prediction.difficulty is not None
            )
            is_exact = (
                prediction.specialization == row.specialization
                and prediction.difficulty == row.difficulty
            )
            accepted += int(is_accepted)
            exact += int(is_exact)
            wrong_role += int(
                prediction.specialization is not None
                and prediction.specialization != row.specialization
            )
            under += int(
                prediction.difficulty is not None
                and DIFFICULTIES.index(prediction.difficulty) < DIFFICULTIES.index(tier)
            )
            family_outcomes.setdefault(row.family, []).append(is_exact)
        total_exact += exact
        lower = wilson(exact, len(selected))
        result[tier] = {
            "rows": len(selected),
            "exact": exact,
            "accepted": accepted,
            "abstained": len(selected) - accepted,
            "wrong_role": wrong_role,
            "under_difficulty": under,
            "wilson_lower": lower,
            "threshold": TARGETS[tier],
            "minimum": MINIMUMS[tier],
            "diagnostic_threshold_met": len(selected) >= MINIMUMS[tier] and lower >= TARGETS[tier],
            "families": len(family_outcomes),
            "fully_correct_families": sum(all(values) for values in family_outcomes.values()),
        }
    return {
        "qualification_claim": False,
        "reason": "Synthetic template variants are not independent qualification evidence",
        "rows": len(rows),
        "exact_pair_accuracy": total_exact / len(rows),
        "tiers": result,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    fit = actions.add_parser("fit")
    fit.add_argument("corpus", type=Path)
    fit.add_argument("artifact", type=Path)
    test = actions.add_parser("evaluate")
    test.add_argument("artifact", type=Path)
    test.add_argument("corpus", type=Path)
    test.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.action == "fit":
        rows, sha = read_examples(args.corpus)
        digest = write_artifact(train(rows, sha), args.artifact)
        print(json.dumps({"training_sha256": sha, "artifact_sha256": digest, "rows": len(rows)}))
    else:
        artifact, artifact_hash = load_artifact(args.artifact)
        rows, sha = read_examples(args.corpus)
        report = evaluate(artifact, rows)
        report.update(
            artifact_sha256=artifact_hash,
            corpus_sha256=sha,
            training_sha256=artifact["training_sha256"],
        )
        args.report.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps(report))


if __name__ == "__main__":
    main()
