"""Entry point for the offline training lifecycle."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

from potbot.domain.errors import InvalidInputError

from .continual import Ledger, checkpoint_sha256
from .lifecycle import _json, prepare, run, verify


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run"):
        command = commands.add_parser(name)
        command.add_argument("recipe", type=Path)
    verification = commands.add_parser("verify")
    verification.add_argument("artifact", type=Path)
    continual = commands.add_parser("continual")
    continual.add_argument("--store", type=Path, required=True)
    actions = continual.add_subparsers(dest="action", required=True)
    for name in ("retain", "register", "retain-checked-case"):
        action = actions.add_parser(name)
        action.add_argument("document", type=Path)
    for name in ("status", "plan"):
        actions.add_parser(name)
    cycle = actions.add_parser("cycle")
    cycle.add_argument("--events", type=Path)
    cycle.add_argument("--plan-only", action="store_true")
    for name in ("execute", "abandon", "seal-qualification", "record-qualification"):
        action = actions.add_parser(name)
        action.add_argument("job_id")
        if name == "record-qualification":
            action.add_argument("document", type=Path)
    pin = commands.add_parser("pin-base")
    pin.add_argument("base", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "pin-base":
            value = {"base_sha256": checkpoint_sha256(args.base)}
        elif args.command == "continual":
            ledger = Ledger(args.store)
            action = args.action.replace("-", "_")
            with redirect_stdout(sys.stderr):
                if action in ("retain", "register", "retain_checked_case"):
                    value = getattr(ledger, action)(
                        _json(args.document.read_text(encoding="utf-8"))
                    )
                elif action in ("execute", "abandon", "seal_qualification"):
                    value = getattr(ledger, action)(args.job_id)
                elif action == "record_qualification":
                    value = ledger.record_qualification(
                        args.job_id, _json(args.document.read_text(encoding="utf-8"))
                    )
                elif action == "cycle":
                    events = _json(args.events.read_text(encoding="utf-8")) if args.events else None
                    value = ledger.cycle(events, plan_only=args.plan_only)
                else:
                    value = getattr(ledger, action)()
        elif args.command == "verify":
            value = verify(args.artifact)
        else:
            job = prepare(args.recipe)
            if args.command == "validate":
                value = job.provenance()
            else:
                with redirect_stdout(sys.stderr):
                    value = run(job)
    except (OSError, ValueError, RuntimeError, ImportError, InvalidInputError) as exc:
        print(f"Training error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(value, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
