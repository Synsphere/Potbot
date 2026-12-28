"""Fresh public synthetic role contrasts; development only, never qualification."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from potbot.evaluation.paraphrase_probes import parse_answer
from potbot.evaluation.semantic_probes import RELATIONS

VERSION = "potbot-semantic-role-contrast-dev-v1"
REVERSE = dict(
    zip(
        RELATIONS,
        ("equivalent", "reverse_only", "forward_only", "contradiction", "neither"),
        strict=True,
    )
)
# One authored scenario per family. The two presentations of a pair are NOT
# independent, nor are these human-authenticated natural-language holdouts.
# The first element identifies the family, not a label in the inference packet.
_FAMILIES = (
    (
        "rcf-001",
        "compatible_independent",
        "neither",
        "The museum's east wing has four windows.",
        "The museum's east wing contains a bench.",
    ),
    (
        "rcf-002",
        "compatible_independent",
        "neither",
        "The baker owns a scooter.",
        "The baker wears glasses.",
    ),
    (
        "rcf-003",
        "compatible_independent",
        "neither",
        "The green notebook has lined pages.",
        "The green notebook is on a shelf.",
    ),
    ("rcf-004", "homophone", "neither", "Oren mentioned the aisle.", "Oren mentioned the isle."),
    (
        "rcf-005",
        "homophone",
        "neither",
        "Rhea wrote the word 'flour'.",
        "Rhea wrote the word 'flower'.",
    ),
    ("rcf-006", "homophone", "neither", "Lena discussed a brake.", "Lena discussed a break."),
    (
        "rcf-007",
        "explicit_contradiction",
        "contradiction",
        "The same oven is switched on.",
        "The same oven is switched off.",
    ),
    (
        "rcf-008",
        "explicit_contradiction",
        "contradiction",
        "There are exactly five bolts in the tray.",
        "There are exactly six bolts in the tray.",
    ),
    (
        "rcf-009",
        "explicit_contradiction",
        "contradiction",
        "Rafi has signed the permit.",
        "Rafi has not signed the permit.",
    ),
    (
        "rcf-010",
        "equivalence_control",
        "equivalent",
        "Jules removed the lid.",
        "Jules took the lid off.",
    ),
    (
        "rcf-011",
        "equivalence_control",
        "equivalent",
        "The parcel arrived before dawn.",
        "Before dawn, the parcel arrived.",
    ),
    (
        "rcf-012",
        "equivalence_control",
        "equivalent",
        "Marnie completed the survey.",
        "Marnie finished the survey.",
    ),
    (
        "rcf-013",
        "specificity_forward",
        "forward_only",
        "Suri bought a tulip.",
        "Suri bought a flower.",
    ),
    (
        "rcf-014",
        "specificity_forward",
        "forward_only",
        "The drum weighs exactly seven kilograms.",
        "The drum weighs more than six kilograms.",
    ),
    (
        "rcf-015",
        "specificity_forward",
        "forward_only",
        "The plumber installed a copper pipe.",
        "The plumber installed a pipe.",
    ),
    (
        "rcf-016",
        "specificity_reverse",
        "reverse_only",
        "An animal crossed the pavement.",
        "A hedgehog crossed the pavement.",
    ),
    (
        "rcf-017",
        "specificity_reverse",
        "reverse_only",
        "The cabinet has at least two shelves.",
        "The cabinet has exactly three shelves.",
    ),
    (
        "rcf-018",
        "specificity_reverse",
        "reverse_only",
        "Yara sent an invitation.",
        "Yara sent a written invitation.",
    ),
)
_PROMPT = (
    "Compare propositions A and B in the same situation and time using their stated "
    "ordinary literal meanings. Mentioned definite entities are the same referents. "
    "equivalent: both imply each other; forward_only: A implies B but not vice versa; "
    "reverse_only: B implies A but not vice versa; contradiction: they cannot both be "
    "true; neither: compatible but neither implies the other. Use uncertain if ambiguous. "
    "Return only JSON with string field relation.\nA: {a}\nB: {b}"
)


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def documents() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Return model-input document, separate gold, and immutable digest manifest.

    Only inference rows (or their A/B texts for a closed NLI model) travel to
    the model. No category, family identity, gold or expected relation is in
    the inference row. Gold is for the offline grader, not a hidden human holdout.
    """
    inputs, gold = [], []
    for family, category, relation, a, b in _FAMILIES:
        for direction, (source, candidate, expected) in enumerate(
            ((a, b, relation), (b, a, REVERSE[relation]))
        ):
            case_id = digest([VERSION, family, direction])
            inputs.append(
                {
                    "case_id": case_id,
                    "a": source,
                    "b": candidate,
                    "prompt": _PROMPT.format(a=source, b=candidate),
                }
            )
            gold.append(
                {
                    "case_id": case_id,
                    "family_id": family,
                    "category": category,
                    "direction": direction,
                    "relation": expected,
                }
            )
    inputs.sort(key=lambda x: x["case_id"])
    gold.sort(key=lambda x: x["case_id"])
    inference = {"schema": VERSION + "/inference", "cases": inputs}
    reference = {"schema": VERSION + "/gold", "cases": gold}
    manifest = {
        "schema": VERSION + "/manifest",
        "evidence_kind": "public_synthetic_development",
        "qualification_eligible": False,
        "training_eligible": False,
        "human_validated": False,
        "family_groups": len(_FAMILIES),
        "presentation_rows": len(inputs),
        "presentations_per_family": 2,
        "independent_rows": False,
        "inference_sha256": digest(inference),
        "gold_sha256": digest(reference),
    }
    return inference, reference, manifest


def grade(replies: dict[str, str | None]) -> dict[str, Any]:
    """Score supplied raw JSON strings only, never dispatch or grant a receipt.

    Missing IDs remain unscored, malformed responses are invalid, uncertain is
    an abstention. Every reverse presentation belongs to the same source family;
    group accuracy requires both directions correct, and consistency alone is
    not correctness. False contradiction on compatible neither and false
    equivalence on any non-equivalent row are separately counted.
    """
    _, gold, manifest = documents()
    known = {row["case_id"] for row in gold["cases"]}
    if not isinstance(replies, dict) or not set(replies) <= known:
        raise ValueError("Unknown case ID or invalid reply mapping")
    results, strata, pairs = [], {}, {}
    false_equivalent = false_neither_contradiction = 0
    for ref in gold["cases"]:
        cid = ref["case_id"]
        value = parse_answer(replies.get(cid), "relation")
        if cid not in replies:
            outcome = "unscored"
        elif value == "uncertain":
            outcome = "needs_review"
        elif value not in RELATIONS:
            outcome = "invalid_format"
        else:
            outcome = "correct" if value == ref["relation"] else "meaning_changed"
        false_equivalent += int(value == "equivalent" and ref["relation"] != "equivalent")
        false_neither_contradiction += int(
            value == "contradiction" and ref["relation"] == "neither"
        )
        row = {**ref, "predicted_relation": value, "outcome": outcome}
        strata.setdefault(ref["category"], Counter())[outcome] += 1
        pairs.setdefault(ref["family_id"], {})[ref["direction"]] = row
        results.append(row)
    correct = definite = consistent = 0
    for pair in pairs.values():
        a, b = pair[0], pair[1]
        correct += int(a["outcome"] == b["outcome"] == "correct")
        if a["predicted_relation"] in RELATIONS and b["predicted_relation"] in RELATIONS:
            definite += 1
            consistent += int(REVERSE[a["predicted_relation"]] == b["predicted_relation"])
    counts = Counter(row["outcome"] for row in results)
    return {
        "schema": VERSION + "/report",
        "manifest": manifest,
        "presentation_outcomes": dict(counts),
        "per_category": {k: dict(v) for k, v in sorted(strata.items())},
        "family_groups_both_correct": correct,
        "family_groups_both_definite": definite,
        "family_groups_direction_consistent": consistent,
        "false_equivalent": false_equivalent,
        "false_contradiction_on_neither": false_neither_contradiction,
        "complete": "unscored" not in counts,
        "results": results,
    }


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("directory", type=Path)
    score = commands.add_parser("grade")
    score.add_argument("replies", type=Path)
    args = parser.parse_args(argv)
    if args.command == "export":
        args.directory.mkdir(parents=True, exist_ok=True)
        for name, document in zip(
            ("inference.json", "gold.json", "manifest.json"), documents(), strict=True
        ):
            with (args.directory / name).open("x", encoding="utf-8") as stream:
                json.dump(document, stream, indent=2, ensure_ascii=False, allow_nan=False)
                stream.write("\n")
    else:
        with args.replies.open(encoding="utf-8") as stream:
            replies = json.load(stream, object_pairs_hook=_unique)
        print(json.dumps(grade(replies), indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
