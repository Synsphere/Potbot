"""Entry point for the offline training lifecycle."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from .lifecycle import prepare, run, verify


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run"):
        command = commands.add_parser(name)
        command.add_argument("recipe", type=Path)
    verification = commands.add_parser("verify")
    verification.add_argument("artifact", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "verify":
            value = verify(args.artifact)
        else:
            job = prepare(args.recipe)
            if args.command == "validate":
                value = job.provenance()
            else:
                with redirect_stdout(sys.stderr):
                    value = run(job)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"Training error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(value, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
