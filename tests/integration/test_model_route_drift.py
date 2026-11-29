"""Read original route evidence through the real isolated PostgreSQL boundary."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from potbot.api import model_route_drift_cli
from potbot.cli import main
from potbot.controller.model_route_outcomes import ModelRouteOutcomeService
from potbot.domain.errors import ScopeDeniedError
from potbot.evaluation.model_route_drift import DriftWindows
from tests.integration.test_model_route_bindings import allocate, rig
from tests.integration.test_model_route_outcomes import complete

pytestmark = pytest.mark.postgres


def test_drift_cli_reads_original_receipts_without_replaying(app_env, monkeypatch, capsys):
    route = rig(app_env)
    service = ModelRouteOutcomeService(route.env.db)
    try:
        captured, _ = complete(route)
        capture = service.capture(route.actor, captured)
        outstanding = allocate(route, "still-unobserved")
        end = datetime.now(UTC)
        start, split = end - timedelta(hours=2), end - timedelta(hours=1)
        before_review = DriftWindows(start, split, end, end)
        original_report = service.drift_report(route.actor, route.policy_id, before_review)
        service.share(route.actor, captured, expected_outcome_sha256=capture["sha256"])
        reviewer = ModelRouteOutcomeService(route.env.other_db)
        reviewer.review(
            route.reviewer,
            captured,
            uuid4(),
            verdict="regression",
            evidence_sha256="c" * 64,
            evaluator_revision="independent-fixture/v1",
        )
        as_of = datetime.now(UTC)
        windows = DriftWindows(start, split, end, as_of)
        assert service.drift_report(route.actor, route.policy_id, before_review) == original_report
        expected = service.drift_report(route.actor, route.policy_id, windows)
        with pytest.raises(ScopeDeniedError):
            ModelRouteOutcomeService(route.env.other_db).drift_report(
                route.reviewer, route.policy_id, windows
            )
        monkeypatch.setattr(
            model_route_drift_cli, "database_context", lambda _: (route.env.db, route.actor)
        )
        assert (
            main(
                [
                    "route-drift",
                    str(route.policy_id),
                    "--workspace",
                    str(route.actor.workspace_id),
                    "--principal",
                    str(route.actor.principal_id),
                    "--start",
                    windows.start.isoformat(),
                    "--split",
                    windows.split.isoformat(),
                    "--end",
                    end.isoformat(),
                    "--as-of",
                    as_of.isoformat(),
                ]
            )
            == 0
        )
        report = json.loads(capsys.readouterr().out)
        assert report == expected
        assert report["baseline_allocations"] == 0 and report["current_allocations"] == 2
        retained = {row["decision_id"]: row for row in report["evidence"]}
        assert retained[str(captured)]["outcome_sha256"] == capture["sha256"]
        assert retained[str(captured)]["compiled_prompt_sha256"]
        assert retained[str(captured)]["review_sha256"] == "c" * 64
        assert retained[outstanding["id"]]["outcome_sha256"] is None
        assert "model output" not in json.dumps(report)
        assert "Find discriminating evidence" not in json.dumps(report)
        comparison = {row["metric"]: row for row in report["cohorts"][0]["metrics"]}
        assert comparison["independent_regression_rate_bps"]["current"]["samples"] == 1
        assert comparison["independent_regression_rate_bps"]["current"]["value"] == 10000
        assert len(route.requests) == 1
    finally:
        route.http.close()
