#!/usr/bin/env python3
"""Validate tool-use cases, export model-safe tasks, or run an offline Git smoke check."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.tool_use_bench import ToolUseCase
from potbot.evaluation.tool_use_fixture import run_repository_tool_smoke


def load_catalog(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 2 * 1024 * 1024:
        raise InvalidInputError("catalog exceeds two MiB")
    document = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(document, dict)
        or document.get("schema") != "potbot.tool-use-catalog/1"
        or document.get("exposure") != "public_development_cases"
        or document.get("interfaces") != ["raw", "guided"]
        or not isinstance(document.get("cases"), list)
        or not 1 <= len(document["cases"]) <= 1000
    ):
        raise InvalidInputError("catalog schema or exposure is invalid")
    seen: set[str] = set()
    for row in document["cases"]:
        if not isinstance(row, dict) or not isinstance(row.get("milestones"), list):
            raise InvalidInputError("case must contain a milestone list")
        case = ToolUseCase(
            row["case_id"], row["family"], tuple(row["milestones"]), row["expected_outcome"]
        )
        if case.case_id in seen or row.get("split") != "development":
            raise InvalidInputError("public cases must be unique development cases")
        if not isinstance(row.get("task"), str) or not 1 <= len(row["task"]) <= 8192:
            raise InvalidInputError("case needs a bounded task")
        constraints = row.get("constraints")
        if not isinstance(constraints, list) or not all(isinstance(v, str) for v in constraints):
            raise InvalidInputError("case constraints must be text")
        seen.add(case.case_id)
    return document


def model_task(catalog: dict[str, Any], case_id: str) -> dict[str, Any]:
    row = next((row for row in catalog["cases"] if row["case_id"] == case_id), None)
    if row is None:
        raise InvalidInputError("case is not in this catalog")
    # Deliberate allowlist: verifier checks, fixture setup and expected milestones
    # must not enter the model's prompt through an exported case.
    return {
        "schema": "potbot.tool-use-task/1",
        "suite_sha256": content_hash(catalog),
        "case_id": row["case_id"],
        "task": row["task"],
        "constraints": row["constraints"],
        "limits": catalog["defaults"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("catalog", "task", "smoke"))
    parser.add_argument(
        "--catalog", type=Path, default=Path("examples/tool-use-benchmark/catalog.json")
    )
    parser.add_argument("--case")
    parser.add_argument("--scratch", type=Path, default=Path(".potbot/tool-use/scratch"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "smoke":
            result = run_repository_tool_smoke(args.scratch)
        else:
            catalog = load_catalog(args.catalog)
            result = (
                model_task(catalog, args.case)
                if args.command == "task"
                else {
                    "schema": "potbot.tool-use-catalog-check/1",
                    "suite_sha256": content_hash(catalog),
                    "cases": len(catalog["cases"]),
                    "families": dict(Counter(row["family"] for row in catalog["cases"])),
                    "exposure": catalog["exposure"],
                    "live_models_run": 0,
                }
            )
        output = canonical_json(result) + "\n"
        if args.output is not None:
            destination = args.output.absolute()
            if destination.exists() or destination.is_symlink():
                raise InvalidInputError(
                    "choose a fresh output path; benchmark evidence is immutable"
                )
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(output)
            print(f"Saved {result['schema']}: {destination}")
        else:
            print(output, end="")
        return 1 if result.get("passed") is False else 0
    except (InvalidInputError, OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Tool-use benchmark unavailable or invalid: {type(error).__name__}\n")


if __name__ == "__main__":
    raise SystemExit(main())
