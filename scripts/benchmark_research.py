#!/usr/bin/env python3
"""Smoke-check the research grader with public authored fixtures; no inference."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.research_fixture import run_research_smoke


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog", type=Path, default=Path("examples/research-benchmark/catalog.json")
    )
    parser.add_argument(
        "--corpus", type=Path, default=Path("examples/research-benchmark/replay-corpus.json")
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        documents = []
        for path in (args.catalog, args.corpus):
            if path.stat().st_size > 2 * 1024 * 1024:
                raise InvalidInputError("research fixture exceeds two MiB")
            document = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise InvalidInputError("research fixture must be an object")
            documents.append(document)
        result = run_research_smoke(*documents)
        output = canonical_json(result) + "\n"
        if args.output is None:
            print(output, end="")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(output)
            print(f"Saved research grader smoke: {args.output}")
        return 0 if result["passed"] else 1
    except (InvalidInputError, OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Research fixture unavailable or invalid: {type(error).__name__}\n")


if __name__ == "__main__":
    raise SystemExit(main())
