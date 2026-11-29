"""Observe, tick, interrupt and explicitly supervise durable atomic task graphs.

A scheduler process only queues *previously checked* Cog operations. It never
claims a native worker or grants a Syn installation new privileges.
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.api.jobs_cli import add_scope_arguments, database_context


def _interval(value: str) -> float:
    try:
        result = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid scheduler interval") from None
    if not math.isfinite(result) or not 0.25 <= result <= 30:
        raise argparse.ArgumentTypeError("interval must be between 0.25 and 30 seconds")
    return result


def _read_applicability_json(path: Path) -> object:
    from potbot.domain.errors import InvalidInputError

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise InvalidInputError("Applicability JSON cannot contain duplicate keys")
        return mapping

    try:
        with path.open("rb") as file:
            payload = file.read(65537)
        if len(payload) <= 65536:
            return json.loads(payload.decode("utf-8"), object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError):
        pass
    raise InvalidInputError("Applicability input requires a bounded UTF-8 JSON file")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot atomic-graphs", description=__doc__)
    add_scope_arguments(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="list owned graph history")
    listing.add_argument("--after")
    listing.add_argument("--limit", type=int, default=25)
    listing.add_argument("--active-only", action="store_true")
    inspect = commands.add_parser("inspect", help="read graph and exact job outcomes")
    inspect.add_argument("graph_id", type=UUID)
    review = commands.add_parser("review-reuse", help="prepare verified workflow evidence")
    review.add_argument("graph_id", type=UUID)
    tick = commands.add_parser("tick", help="run one explicitly authorized scheduler pass")
    tick.add_argument("--graphs", type=int, default=20)
    tick.add_argument("--leaves", type=int, default=8)
    tick.add_argument("--after")
    worker = commands.add_parser("worker", help="opt in to continuously tick admitted graphs")
    worker.add_argument("--interval", type=_interval, default=2.0)
    worker.add_argument("--graphs", type=int, default=20)
    worker.add_argument("--leaves", type=int, default=8)
    stop = commands.add_parser("interrupt", help="fence future dispatch and cancel linked jobs")
    stop.add_argument("graph_id", type=UUID)
    stop.add_argument("--confirm", action="store_true", required=True)
    proposal = commands.add_parser("memory-propose", help="retain a verified workflow proposal")
    proposal.add_argument("graph_id", type=UUID)
    proposal.add_argument("--review-sha256", required=True)
    proposal.add_argument("--snapshot-id", required=True, type=UUID)
    proposal.add_argument("--subject-ref", required=True)
    proposal.add_argument("--item-key", required=True)
    proposal.add_argument("--expected-head", type=UUID)
    proposal.add_argument("--valid-from", help="inclusive timestamp or open; omitted is unknown")
    proposal.add_argument("--valid-until", help="exclusive timestamp or open; omitted is unknown")
    for name in ("memory-approve", "memory-reject"):
        decision = commands.add_parser(name, help=name.removeprefix("memory-") + " a proposal")
        decision.add_argument("revision_id", type=UUID)
        decision.add_argument("--proposal-sha256", required=True)
        decision.add_argument("--confirm", required=True, action="store_true")
    memory_inspect = commands.add_parser("memory-inspect", help="read a proposal and its decision")
    memory_inspect.add_argument("revision_id", type=UUID)
    memory_head = commands.add_parser("memory-head", help="read the current accepted workflow")
    memory_head.add_argument("item_id", type=UUID)
    history = commands.add_parser("memory-as-of", help="read accepted workflow history")
    history.add_argument("item_id", type=UUID)
    history.add_argument("--valid-at", required=True)
    history.add_argument("--known-at", required=True)
    bind = commands.add_parser(
        "memory-bind-guard", help="bind an approved revision to checked preconditions"
    )
    bind.add_argument("item_id", type=UUID)
    bind.add_argument("--head", required=True, type=UUID)
    bind.add_argument("--definition", required=True, type=Path)
    bind.add_argument("--need", type=UUID)
    bind.add_argument("--need-target")
    bind.add_argument("--confirm", required=True, action="store_true")
    observe = commands.add_parser(
        "memory-observe-target", help="record measured applicability inputs"
    )
    observe.add_argument("repository_id", type=UUID)
    observe.add_argument("target")
    observe.add_argument("--manifest", required=True, type=Path)
    observe.add_argument("--expected-observation")
    observe.add_argument("--confirm", required=True, action="store_true")
    target = commands.add_parser("memory-target", help="read the current target observation")
    target.add_argument("repository_id", type=UUID)
    target.add_argument("target")
    applicability = commands.add_parser(
        "memory-applicability", help="read or assess current workflow applicability"
    )
    applicability.add_argument("item_id", type=UUID)
    applicability.add_argument("target")
    applicability.add_argument("--assess", action="store_true")
    args = parser.parse_args(argv)

    from potbot.api.operations_cli import _setup_token
    from potbot.controller.atomic_graph_pump import AtomicGraphPump
    from potbot.controller.atomic_graph_runtime import AtomicGraphService
    from potbot.domain.errors import DomainError

    try:
        database, context = database_context(args)
        if args.command in {
            "memory-bind-guard",
            "memory-observe-target",
            "memory-applicability",
            "memory-target",
        }:
            from potbot.memory.workflow_applicability import WorkflowApplicabilityService

            check = WorkflowApplicabilityService(database)
            if args.command == "memory-bind-guard":
                result = check.bind(
                    context,
                    args.item_id,
                    args.head,
                    _read_applicability_json(args.definition),
                    setup_token=_setup_token(),
                    need=args.need,
                    need_target=args.need_target,
                )
            elif args.command == "memory-observe-target":
                result = check.observe(
                    context,
                    args.repository_id,
                    args.target,
                    _read_applicability_json(args.manifest),
                    expected=args.expected_observation,
                    setup_token=_setup_token(),
                )
            elif args.command == "memory-target":
                result = check.target(context, args.repository_id, args.target)
            else:
                result = check.applicability(context, args.item_id, args.target, assess=args.assess)
            print(json.dumps(result, sort_keys=True), flush=True)
            return 0
        if args.command.startswith("memory-"):
            from potbot.memory.workflow_admission import WorkflowMemoryService
            from potbot.memory.workflow_validity import WorkflowValidity

            memory = WorkflowMemoryService(database)
            if args.command == "memory-propose":
                validity = None
                if args.valid_from is not None or args.valid_until is not None:
                    validity = WorkflowValidity(args.valid_from, args.valid_until)
                result = memory.propose(
                    context,
                    args.snapshot_id,
                    args.subject_ref,
                    args.item_key,
                    args.graph_id,
                    args.review_sha256,
                    args.expected_head,
                    setup_token=_setup_token(),
                    validity=validity,
                )
            elif args.command in {"memory-approve", "memory-reject"}:
                result = memory.decide(
                    context,
                    args.revision_id,
                    args.proposal_sha256,
                    approve=args.command == "memory-approve",
                    setup_token=_setup_token(),
                )
            elif args.command == "memory-inspect":
                result = memory.inspect(context, args.revision_id)
            elif args.command == "memory-as-of":
                result = memory.as_of(
                    context, args.item_id, valid_at=args.valid_at, known_at=args.known_at
                )
            else:
                result = memory.head(context, args.item_id)
            print(json.dumps(result, sort_keys=True), flush=True)
            return 0
        service = AtomicGraphService(database)
        pump = AtomicGraphPump(service)
        if args.command == "list":
            result = pump.list(
                context, after=args.after, limit=args.limit, active_only=args.active_only
            )
        elif args.command == "inspect":
            result = service.inspect(context, args.graph_id)
        elif args.command == "review-reuse":
            result = service.review_reuse(context, args.graph_id)
        elif args.command == "interrupt":
            if not args.confirm:
                parser.error("interrupt requires --confirm")
            # Stopping needs graph ownership; no operator setup secret is needed
            # beyond the authenticated workspace principal for cancellation.
            result = service.interrupt(context, args.graph_id)
        elif args.command == "tick":
            result = pump.pass_once(
                context,
                setup_token=_setup_token(),
                after=args.after,
                graphs=args.graphs,
                leaves_per_graph=args.leaves,
            )
        else:
            # This is a foreground, explicitly opted-in local service.
            # Termination does not cancel already queued or dispatched jobs.
            stopped = False

            def request_stop(_signal: int, _frame: object) -> None:
                nonlocal stopped
                stopped = True

            for number in (signal.SIGINT, signal.SIGTERM):
                signal.signal(number, request_stop)
            cursor: str | None = None
            while not stopped:
                # Fetch the current operator credential each tick so revocation
                # takes effect without restarting this process.
                result = pump.pass_once(
                    context,
                    setup_token=_setup_token(),
                    after=cursor,
                    graphs=args.graphs,
                    leaves_per_graph=args.leaves,
                )
                cursor = result["next_cursor"]
                events = [
                    {
                        "graph_id": item["graph_id"],
                        "decision": item["decision"],
                        "launched": item["launched"],
                    }
                    for item in result["decisions"]
                    if item["decision"] != "no_dispatch"
                ]
                if events:
                    print(json.dumps({"events": events}, sort_keys=True), flush=True)
                # Bounded sleep allows SIGTERM/CTRL-C to stop promptly.
                deadline = time.monotonic() + args.interval
                while not stopped and time.monotonic() < deadline:
                    time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
            return 0
        print(json.dumps(result, sort_keys=True), flush=True)
        return 0
    except DomainError as error:
        # Never print setup tokens, private job inputs, or raw SQL/HTTP bodies.
        print(
            json.dumps(
                {"error": error.code.value if hasattr(error, "code") else type(error).__name__}
            ),
            flush=True,
        )
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
