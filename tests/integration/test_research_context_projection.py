"""Exercise a normal routed job and its raw evidence binding through PostgreSQL."""

import json
from uuid import UUID, uuid4

import pytest

from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.models.research_step import RESEARCH_FACTS
from tests.integration import test_hosted_gateway as provider
from tests.integration.test_routed_reasoning import (
    PROPOSALS,
    ROLES,
    _fixture_packet,
    _queue_current_stage,
    _worker,
    routed,
)

__all__ = ["routed"]
pytestmark = pytest.mark.postgres


def test_worker_sees_projection_and_source_while_controller_retains_frozen_rows(
    routed, monkeypatch
):
    controller = RoutedReasoning(routed.env.db)
    run_id = uuid4()
    facts = {"kind": "counts", "labels": ["listed", "held"], "values": ["listed", "listed"]}
    excerpt = {"id": "A", "quote": "The listing still requires confirmation."}
    raw = [{"schema": RESEARCH_FACTS, "facts": facts}, excerpt]
    plan = routed.plan | {"evidence": raw}
    controller.start(routed.actor, run_id, plan)
    stage = _queue_current_stage(routed, run_id, ROLES[0])
    wire = provider.wire
    observed = []

    def response():
        observed.append(_fixture_packet(routed.requests[-1])["evidence"])
        return wire((json.dumps(PROPOSALS),))

    monkeypatch.setattr(provider, "wire", response)
    assert _worker(routed, "succeeded")["id"] == stage["job_id"]
    assert observed == [
        [{"facts": {"kind": "counts", "counts": {"listed": 2, "held": 0}}}, excerpt]
    ]
    with routed.env.db.transaction(routed.actor) as conn:
        stored = conn.execute(
            "SELECT facts FROM model_route_compiled_prompts WHERE workspace_id=%s AND decision_id=%s",
            (routed.actor.workspace_id, UUID(stage["decision_id"])),
        ).fetchone()
        assert stored["facts"]["evidence"] == raw
        saved = conn.execute(
            "SELECT plan FROM routed_reasoning_runs WHERE workspace_id=%s AND id=%s",
            (routed.actor.workspace_id, run_id),
        ).fetchone()
        assert saved["plan"]["evidence"] == raw
