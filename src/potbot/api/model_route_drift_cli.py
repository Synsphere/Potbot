"""Compare retained model-route health for two equal, adjacent time windows."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from potbot.api.jobs_cli import add_scope_arguments, database_context
from potbot.api.wire import OperationSemantics, error_response
from potbot.controller.model_route_outcomes import ModelRouteOutcomeService
from potbot.evaluation.model_route_drift import DriftWindows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot route-drift", description=__doc__)
    add_scope_arguments(parser)
    parser.add_argument("policy_id", type=UUID)
    parser.add_argument("--start", type=datetime.fromisoformat, required=True)
    parser.add_argument("--split", type=datetime.fromisoformat, required=True)
    parser.add_argument("--end", type=datetime.fromisoformat, required=True)
    parser.add_argument(
        "--as-of",
        type=datetime.fromisoformat,
        help="Include only evidence retained by this timestamp; defaults to now",
    )
    parser.add_argument("--minimum", type=int, default=12, help="Minimum known samples per metric")
    args = parser.parse_args(argv)

    try:
        windows = DriftWindows(args.start, args.split, args.end, args.as_of or datetime.now(UTC))
        database, actor = database_context(args)
        report = ModelRouteOutcomeService(database).drift_report(
            actor, args.policy_id, windows, minimum=args.minimum
        )
        print(json.dumps(report, sort_keys=True))
        return 0
    except Exception as error:
        response = error_response(error, semantics=OperationSemantics(read_only=True))
        print(json.dumps(response.body, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
