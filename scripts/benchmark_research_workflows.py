#!/usr/bin/env python3
"""Preflight or run W01/W02 against an explicitly selected running local model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.research_workflow_runner import run_research_workflows, workflow_plan


def read_document(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 2 * 1024 * 1024:
        raise InvalidInputError("Research input exceeds two MiB")
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise InvalidInputError("Research input must be a JSON object")
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "run"))
    parser.add_argument(
        "--catalog", type=Path, default=Path("examples/research-benchmark/workflow-catalog.json")
    )
    parser.add_argument(
        "--worlds", type=Path, default=Path("examples/research-benchmark/workflow-worlds.json")
    )
    parser.add_argument("--model")
    parser.add_argument("--revision")
    parser.add_argument("--base-url")
    parser.add_argument("--cases", nargs="+", default=["W01", "W02"])
    parser.add_argument("--interfaces", nargs="+", default=["raw", "guided"])
    parser.add_argument("--max-output-tokens", type=int, default=512)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--expected-plan-sha256")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        catalog, corpus = read_document(args.catalog), read_document(args.worlds)
        if args.command == "preflight":
            if not args.model or not args.revision or not args.base_url:
                raise InvalidInputError(
                    "Preflight requires model, revision and explicit loopback base URL"
                )
            result = workflow_plan(
                catalog,
                corpus,
                model=args.model,
                revision=args.revision,
                base_url=args.base_url,
                cases=tuple(args.cases),
                interfaces=tuple(args.interfaces),
                max_output_tokens=args.max_output_tokens,
            )
            if args.output is not None:
                with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                    json.dump(result, stream, indent=2)
                    stream.write("\n")
            print(json.dumps(result, indent=2))
            return 0
        if args.plan is None or args.expected_plan_sha256 is None or args.output is None:
            raise InvalidInputError(
                "Run requires a saved plan, its exact expected SHA-256 and a fresh output directory"
            )
        plan = read_document(args.plan)
        result = run_research_workflows(
            catalog=catalog,
            corpus=corpus,
            plan=plan,
            expected_plan_sha256=args.expected_plan_sha256,
            directory=args.output,
        )
        print(
            json.dumps(
                {
                    "summary": str(args.output / "summary.json"),
                    "episodes": result["episodes"],
                    "generation_requests": result["generation_requests"],
                    "model_qualified": False,
                },
                indent=2,
            )
        )
        return 0
    except (InvalidInputError, OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(
            2, f"Research workflow unavailable or invalid: {type(error).__name__}: {error}\n"
        )


if __name__ == "__main__":
    raise SystemExit(main())
