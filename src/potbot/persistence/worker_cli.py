"""Run scoped outbox workers with environment or native vault credentials."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.credentials import resolve_postgres_dsn
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, DomainError, ScopeDeniedError
from potbot.persistence.artifacts import ArtifactStore, LocalArtifactBackend
from potbot.persistence.database import Database
from potbot.persistence.outbox import FixtureWorker, Outbox

if TYPE_CHECKING:
    from potbot.memory.workflow_revalidation import WorkflowRevalidationWorker


def _run_revalidation(
    worker: WorkflowRevalidationWorker,
    context: WorkspaceContext,
    lease_seconds: float,
) -> int:
    stopped = False

    def stop(_signal: int, _frame: object) -> None:
        nonlocal stopped
        stopped = True

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    paused: str | None = None
    schema_ready = False
    try:
        while not stopped:
            wait_reason = None
            try:
                if not schema_ready:
                    worker.require_schema(context)
                    schema_ready = True
                result = worker.run_once(context, lease_seconds=lease_seconds)
            except CapabilityUnavailableError:
                result = None
                wait_reason = "schema_unavailable"
                schema_ready = False
            except ScopeDeniedError:
                result = None
                wait_reason = "authority_unavailable"
            if wait_reason != paused:
                state = "waiting" if wait_reason is not None else "resumed"
                print(
                    json.dumps({"schema_version": 1, "state": state, "reason": wait_reason}),
                    flush=True,
                )
                paused = wait_reason
            if wait_reason is not None:
                if not stopped:
                    time.sleep(5)
                continue
            if result is not None:
                print(
                    json.dumps({"schema_version": 1, "result": result}, sort_keys=True), flush=True
                )
            if not stopped and (result is None or result["status"] == "lease_lost"):
                time.sleep(1)
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, prog="potbot worker")
    parser.add_argument("--workspace-id", required=True, type=UUID)
    parser.add_argument("--principal-id", required=True, type=UUID)
    parser.add_argument("--schema", default="potbot")
    parser.add_argument("--artifact-root", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    enqueue = commands.add_parser("enqueue-fixture", help="commit a harmless event and fixture job")
    enqueue.add_argument("--key", required=True)
    enqueue.add_argument("--text", default="fixture payload")
    run = commands.add_parser("run-once", help="claim and complete at most one fixture job")
    run.add_argument("--worker-id", default="fixture-worker")
    run.add_argument("--lease-seconds", type=float, default=30)
    for name, help_text in (
        ("revalidate-once", "process at most one workflow revalidation"),
        ("revalidate", "run the scoped workflow revalidation worker in the foreground"),
    ):
        revalidate = commands.add_parser(name, help=help_text)
        revalidate.add_argument("--worker-id", default="workflow-revalidation")
        revalidate.add_argument("--lease-seconds", type=float, default=30)
    inspect = commands.add_parser("inspect", help="read a workspace-scoped job")
    inspect.add_argument("job_id", type=UUID)
    args = parser.parse_args(argv)
    if args.command in {"enqueue-fixture", "run-once"} and args.artifact_root is None:
        parser.error(f"{args.command} requires --artifact-root")
    try:
        dsn = resolve_postgres_dsn()
        db = Database(dsn, args.schema)
        context = WorkspaceContext(args.workspace_id, args.principal_id)
        outbox = Outbox(db)
        result: dict[str, Any] | None
        if args.command in {"enqueue-fixture", "run-once"}:
            artifacts = ArtifactStore(db, LocalArtifactBackend(args.artifact_root))
            if args.command == "enqueue-fixture":
                payload = artifacts.put(context, args.text.encode(), "text/plain")
                result = outbox.publish(
                    context,
                    key=args.key,
                    event_type="fixture_requested",
                    details={},
                    payload_id=payload["id"],
                )
            else:
                result = FixtureWorker(outbox, artifacts, args.worker_id).run_once(
                    context, lease_seconds=args.lease_seconds
                )
        elif args.command in {"revalidate-once", "revalidate"}:
            from potbot.memory.workflow_revalidation import WorkflowRevalidationWorker

            worker = WorkflowRevalidationWorker(db, args.worker_id)
            if args.command == "revalidate":
                return _run_revalidation(worker, context, args.lease_seconds)
            worker.require_schema(context)
            result = worker.run_once(context, lease_seconds=args.lease_seconds)
        else:
            result = outbox.inspect(context, args.job_id)
        print(json.dumps({"schema_version": 1, "result": result}, default=str, sort_keys=True))
        return 0
    except DomainError as error:
        print(json.dumps({"schema_version": 1, "error": error.to_dict()}), file=sys.stderr)
        return 2
    except Exception:
        print(
            '{"schema_version":1,"error":{"code":"internal_error",'
            '"message":"The worker operation failed."}}',
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
