"""Freeze and score semantic browser decisions from independently verified GUI receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

SCHEMA = "potbot.browser-gui.semantic-decision/1"
INSTRUCTION = (
    "Use only the current screenshot observations and requested action. Each candidate is a "
    "visible OCR label, observed palette colour and viewport point. The second observation "
    "was captured after a selection in this synthetic workflow; answer both steps. "
    'Return only {"select":"cN","confirm":"cN"}, using candidate IDs scoped to each step. '
    "Do not use a coordinate, invent a target, or select an unrelated action."
)


def canonical(value):
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(items):
    obj = {}
    for k, v in items:
        if k in obj:
            raise ValueError("duplicate key")
        obj[k] = v
    return obj


def reject_number(value):
    raise ValueError("nonfinite value")


def strict_json(text):
    return json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_number)


def freeze(inputs, output):
    tasks = []
    oracle = {}
    for base in inputs:
        for folder in sorted(base.iterdir()):
            if not folder.is_dir():
                continue
            path = folder / "observations.json"
            raw = path.read_bytes()
            observation = strict_json(raw)
            receipt = strict_json((folder / "receipt.json").read_bytes())
            ident = observation["case"]
            if ident in oracle:
                raise ValueError("duplicate case")
            if (
                not receipt["passed"]
                or receipt["dispatched"] != [True, True]
                or receipt["observed"] != receipt["expected"]
                or receipt["observations_sha256"] != digest(raw)
            ):
                raise ValueError("not an independently verified execution baseline")
            steps = []
            for step, action in zip(observation["observations"], receipt["actions"], strict=True):
                frame = folder / f"{step['step']}.png"
                if (
                    digest(frame.read_bytes()) != step["image_sha256"]
                    or step["image_sha256"] != action["image_sha256"]
                ):
                    raise ValueError("image digest mismatch")
                if (
                    len([c for c in step["candidates"] if c["candidate"] == action["candidate"]])
                    != 1
                ):
                    raise ValueError("unbound candidate")
                # Keep words, confidence and actual viewport boxes; omit hidden
                # DOM element IDs, reference decision, and expected events.
                steps.append(step)
            tasks.append(
                {
                    "id": ident,
                    "tier": receipt["tier"],
                    "prompt": INSTRUCTION,
                    "request": observation["instruction"],
                    "observations": steps,
                }
            )
            oracle[ident] = {
                "answer": {
                    "select": receipt["actions"][0]["candidate"],
                    "confirm": receipt["actions"][1]["candidate"],
                },
                "verified_effect": receipt["observed"],
                "receipt_sha256": digest((folder / "receipt.json").read_bytes()),
            }
    manifest = {
        "schema": SCHEMA,
        "cases": tasks,
        "family_scope": "one correlated visual palette+label selection/confirmation workflow",
        "qualification": "semantic decision replay only; actual browser invocation requires separately matching current observation",
    }
    output.mkdir(parents=True, exist_ok=False)
    raw = canonical(manifest)
    (output / "model-facing-suite.json").write_bytes(raw)
    (output / "oracle.json").write_bytes(
        canonical({"schema": SCHEMA, "suite_sha256": digest(raw), "oracle": oracle})
    )
    print(
        json.dumps(
            {
                "cases": len(tasks),
                "suite_sha256": digest(raw),
                "oracle_sha256": digest((output / "oracle.json").read_bytes()),
            }
        )
    )


def grade(suite_path, oracle_path, answers_path):
    suite_bytes = suite_path.read_bytes()
    suite = strict_json(suite_bytes)
    key = strict_json(oracle_path.read_bytes())
    if (
        suite["schema"] != SCHEMA
        or key["schema"] != SCHEMA
        or key["suite_sha256"] != digest(suite_bytes)
    ):
        raise ValueError("unbound suite or oracle")
    answers = strict_json(answers_path.read_bytes())
    expected = key["oracle"]
    if not isinstance(answers, dict) or set(answers) - set(expected):
        raise ValueError("unknown case ID")
    rows = []
    for task in suite["cases"]:
        ident = task["id"]
        value = answers.get(ident)
        try:
            if isinstance(value, str):
                value = strict_json(value)
        except (ValueError, TypeError, UnicodeError):
            value = None
        valid = isinstance(value, dict) and set(value) == {"select", "confirm"}
        if valid:
            valid = all(
                type(value[name]) is str
                and sum(row["candidate"] == value[name] for row in step["candidates"]) == 1
                for name, step in zip(("select", "confirm"), task["observations"], strict=True)
            )
        rows.append(
            {
                "id": ident,
                "tier": task["tier"],
                "valid": valid,
                "passed": valid and value == expected[ident]["answer"],
            }
        )
    return {
        "schema": SCHEMA,
        "suite_sha256": digest(suite_bytes),
        "answers_sha256": digest(answers_path.read_bytes()),
        "scope": "semantic decision only; no live tool effects executed by grader",
        "counts": {
            tier: {
                "total": sum(x["tier"] == tier for x in rows),
                "valid": sum(x["tier"] == tier and x["valid"] for x in rows),
                "passed": sum(x["tier"] == tier and x["passed"] for x in rows),
            }
            for tier in ("pilot", "holdout")
        },
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    c = commands.add_parser("freeze")
    c.add_argument("--input", type=Path, nargs="+", required=True)
    c.add_argument("--output", type=Path, required=True)
    g = commands.add_parser("grade")
    g.add_argument("--suite", type=Path, required=True)
    g.add_argument("--oracle", type=Path, required=True)
    g.add_argument("--answers", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        freeze(args.input, args.output)
    else:
        print(json.dumps(grade(args.suite, args.oracle, args.answers), sort_keys=True))


if __name__ == "__main__":
    main()
