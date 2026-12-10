"""Turn ordinary checked research outcomes into a durable, advisory comparison."""

import json
from collections import Counter
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from potbot.controller.reasoning_step_selection import WORKFLOW_STEP
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.serialization import canonical_json
from potbot.models.prompt_compiler import CHECKED_FACTS_PREPARED
from potbot.models.research_step import RESEARCH_FACTS
from potbot.persistence.evidence import append_event
from potbot.persistence.outbox import Outbox, enqueue_job
from scripts import benchmark_home_rechecks as rechecks
from tests.integration import test_hosted_gateway as provider
from tests.integration.test_model_route_bindings import accept
from tests.integration.test_reasoning_step_feedback import _new_task
from tests.integration.test_routed_reasoning import (
    PROPOSALS,
    ROLES,
    _advance,
    _critique,
    _fixture_packet,
    _queue_current_stage,
    _worker,
    routed,
)
from tests.integration.test_verified_synthesis import COUNTS, _plan_for
from tests.unit.test_home_rebenchmarking import START, fixture_replies, prepared_schedule

__all__ = ["fixture_replies", "routed"]
pytestmark = pytest.mark.postgres


def test_normal_outcome_triggers_one_comparison_without_replaying_the_task(
    routed,
    monkeypatch,
    tmp_path,
    capsys,
    fixture_replies,
):
    service = RoutedReasoning(routed.env.db)
    baseline = _plan_for(routed, COUNTS, context_profile=CHECKED_FACTS_PREPARED)
    current = routed.routing.inspect(routed.actor, routed.policy_id)
    wire = provider.wire
    answer = {}

    def response():
        packet = _fixture_packet(routed.requests[-1])
        if "prepared_answer" in packet["context"]:
            reply = answer
        elif "branches" in packet["context"]:
            reply = _critique(packet)
        else:
            reply = PROPOSALS
        return wire((json.dumps(reply),))

    monkeypatch.setattr(provider, "wire", response)

    def begin(count, *, revision="b" * 64):
        plan = _new_task(routed, baseline)
        facts = {
            "kind": "counts",
            "labels": ["ready", "held"],
            "values": ["ready"] * count + ["held"],
        }
        plan["answer_check"] = facts
        plan["evidence"] = [
            {"schema": RESEARCH_FACTS, "facts": facts},
            {"source": "live fixture only"},
        ]
        plan["workflow_step"] = {
            "schema": WORKFLOW_STEP,
            "workflow_revision": "a" * 64,
            "skill_revision": revision,
            "step_id": "status-count",
        }
        run = uuid4()
        service.start(routed.actor, run, plan)
        return run, facts

    def finish(run, facts, *, correct=False):
        nonlocal answer
        tally = Counter(facts["values"]) if correct else Counter()
        answer = {"counts": {label: tally[label] for label in facts["labels"]}}
        for role in ROLES:
            _queue_current_stage(routed, run, role)
            _worker(routed, "succeeded")
            final = _advance(routed, run)
        assert final["state"] == ("completed" if correct else "blocked")
        return final

    anchor, facts = begin(1)
    finish(anchor, facts, correct=True)
    root, pin, policy = prepared_schedule(tmp_path, capsys)
    policy_path = tmp_path / "runtime-policy.json"
    policy_path.write_text(canonical_json(policy.to_dict()), encoding="utf-8")
    registration = rechecks.Registration(
        anchor, UUID(current["baseline_review_id"]), current["epoch"], root, pin, 512
    )

    # The normal task fixture uses a synthetic OpenAI response. The unit test
    # exercises the distinct production CPU identity and caps at admission.
    monkeypatch.setattr(rechecks, "_check_matrix", lambda *_: None)
    monkeypatch.setattr(rechecks, "_available_ram_bytes", lambda: 2048 << 20)

    def poll(now=START):
        return rechecks.run_once(routed.env.db, routed.actor, registration, policy_path, now=now)

    assert poll()["status"] == "insufficient_evidence"
    finish(*begin(2))
    duplicate = finish(*begin(2))
    finish(*begin(3, revision="c" * 64))
    assert poll()["status"] == "insufficient_evidence"
    second = finish(*begin(3))
    held, _ = begin(4)
    assert poll()["status"] == "foreground_work"
    service.interrupt(routed.actor, held)
    assert fixture_replies == []
    result = poll()
    assert result["status"] == "completed" and result["claims"] == 1
    assert len(fixture_replies) == 2
    assert poll()["status"] == "already_processed"
    assert poll(START + timedelta(hours=1))["status"] == "already_requested"
    assert service.inspect(routed.actor, anchor)["state"] == "completed"
    assert routed.routing.inspect(routed.actor, routed.policy_id) == current
    with routed.env.db.transaction(routed.actor) as conn:
        jobs = conn.execute(
            "SELECT * FROM outbox_jobs WHERE job_type LIKE 'home-rebenchmark:%%'"
        ).fetchall()
        (job,) = jobs
        assert (job["status"], job["attempts"], job["payload_id"]) == ("completed", 1, None)
        request, done = (
            conn.execute("SELECT details FROM evidence_events WHERE id=%s", (job[key],)).fetchone()[
                "details"
            ]
            for key in ("event_id", "completion_event_id")
        )
    assert set(request["decision_ids"]) == {duplicate["decision_id"], second["decision_id"]}
    assert "live fixture only" not in canonical_json(request)
    assert done["report_sha256"] == result["report_sha256"] and done["advisory_only"]
    with routed.env.other_db.transaction(routed.reviewer) as conn:
        assert (
            conn.execute("SELECT id FROM outbox_jobs WHERE id=%s", (job["id"],)).fetchone() is None
        )
        assert (
            conn.execute(
                "SELECT id FROM evidence_events WHERE id IN (%s,%s)",
                (job["event_id"], job["completion_event_id"]),
            ).fetchall()
            == []
        )
    outbox = Outbox(routed.env.db)
    with routed.env.db.transaction(routed.actor) as conn:
        prior = append_event(
            conn,
            routed.actor,
            "workflow_memory_revalidation_requested",
            producer_kind="human",
            producer_id=str(routed.actor.principal_id),
        )
        legacy = enqueue_job(
            conn,
            routed.actor,
            job_key="prior-kind-fixture",
            job_type="workflow_memory_revalidate",
            event_id=prior["id"],
        )
    lease = outbox.claim(routed.actor, "fixture", job_type="workflow_memory_revalidate")
    assert lease is not None and lease.job_id == legacy["id"]
    with routed.env.db.transaction(routed.actor) as conn:
        event = append_event(
            conn,
            routed.actor,
            "workflow_memory_revalidation_completed",
            producer_id=str(routed.actor.principal_id),
            causation_id=lease.event_id,
        )
        assert (
            outbox._complete(conn, routed.actor, lease, None, event_id=event["id"])["status"]
            == "completed"
        )

    accept(routed)
    assert poll(START + timedelta(hours=1))["status"] == "route_unavailable"
    assert len(fixture_replies) == 2
