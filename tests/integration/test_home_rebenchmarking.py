"""Turn ordinary checked research outcomes into a durable, advisory comparison."""

import json
from collections import Counter
from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from potbot.controller.model_route_bindings import worker_admission_identity
from potbot.controller.reasoning_step_selection import WORKFLOW_STEP
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.prompt_compiler import CHECKED_FACTS_PREPARED
from potbot.models.providers.contracts import OLLAMA_CPU_ORIGIN
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT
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
from tests.unit.test_home_rebenchmarking import START, fixture_replies, prepared_schedule

__all__ = ["fixture_replies", "routed"]
pytestmark = pytest.mark.postgres


def _prepared_plan(routed, model):
    """Accept the same CPU route that will be the incumbent in the comparison."""
    source = routed.plan["stages"][-1]
    manifest = routed.routing.inspect(routed.actor, UUID(source["policy_id"]))["manifest"]
    stage_request = deepcopy(source["request"])
    stage_request["selected_models"] = [{"provider": "ollama", "model": model, "role": "reasoning"}]
    stage_request["input"]["max_output_tokens"] = 128
    with routed.env.db.transaction(routed.actor) as conn:
        conn.execute(
            "INSERT INTO model_catalog(workspace_id,id,canonical_model,role)"
            " VALUES (%s,%s,%s,'reasoning')",
            (routed.actor.workspace_id, uuid4(), model),
        )
    target = manifest["baseline"]
    target["operation_id"] = next(
        row["id"]
        for row in routed.routing.workbench.catalogue.list(routed.actor)["items"]
        if row["reference"] == f"model:{model}"
    )
    target["executor"]["selected_models"] = stage_request["selected_models"]
    target["runtime_identity_sha256"] = worker_admission_identity(
        target, {"policySha256": routed.policy.fingerprint}
    )
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": model,
        "role": "synthesizer",
        "variant": ROLE_SCHEMA_VARIANT,
        "output_contract": "json_object_v1",
        "context_profile": CHECKED_FACTS_PREPARED,
    }
    routed.policy_id = uuid4()
    routed.routing.create(
        routed.actor,
        routed.policy_id,
        reviewer_id=routed.reviewer.principal_id,
        role="reasoning",
        atomic_kind=manifest["atomic_kind"],
        baseline=target,
        candidate=target | {"runtime_identity_sha256": "c" * 64},
        prompt_contract_sha256=content_hash(recipe),
        evaluation_plan_sha256=manifest["evaluation_plan_sha256"],
    )
    routed.routing.configure_prompt(routed.actor, routed.policy_id, recipe)
    accept(routed)
    routed.routing.transition(routed.actor, routed.policy_id, expected_epoch=1, stage="shadow")
    return routed.plan | {
        "stages": [
            *routed.plan["stages"][:-1],
            source | {"policy_id": str(routed.policy_id), "request": stage_request},
        ],
    }


def test_normal_outcome_triggers_one_comparison_without_replaying_the_task(
    request,
    monkeypatch,
    tmp_path,
    capsys,
    fixture_replies,
):
    root, pin, local_policy = prepared_schedule(tmp_path, capsys)
    policy_factory = provider.HostedPolicy

    def fixture_policy(*, rules, **kwargs):
        return policy_factory(rules=(*rules, *local_policy.rules), **kwargs)

    monkeypatch.setattr(provider, "HostedPolicy", fixture_policy)
    routed = request.getfixturevalue("routed")
    service = RoutedReasoning(routed.env.db)
    incumbent = local_policy.rules[0]
    baseline = _prepared_plan(routed, incumbent.model)
    current = routed.routing.inspect(routed.actor, routed.policy_id)
    wire = provider.wire
    answer = {}
    foreground_calls = []

    def response():
        packet = _fixture_packet(routed.requests[-1])
        reply = _critique(packet) if "branches" in packet["context"] else PROPOSALS
        return wire((json.dumps(reply),))

    def http_reply(req):
        if req.url.host != "127.0.0.1":
            return routed.http.send(req)
        assert str(req.url).startswith(OLLAMA_CPU_ORIGIN + "/api/")
        if req.method == "GET":
            assert req.url.path in {"/api/tags", "/api/ps"}
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": incumbent.model,
                            "digest": incumbent.ollama_manifest_sha256,
                            "size_vram": 0,
                        }
                    ]
                },
            )
        assert req.method == "POST" and req.url.path == "/api/chat"
        body = json.loads(req.content)
        assert body["model"] == incumbent.model
        assert body["options"]["num_gpu"] == 0 and body["options"]["num_thread"] == 1
        assert body["options"]["num_predict"] == 128 and body["think"] is False
        prompt = next(row["content"] for row in body["messages"] if row["role"] == "user")
        assert "prepared_answer" in json.loads(prompt.split("Input data (JSON)\n", 1)[1])["context"]
        assert set(body["format"]["properties"]) == {"counts"}
        foreground_calls.append(body["model"])
        return httpx.Response(
            200,
            json={
                "model": incumbent.model,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(answer)},
                "prompt_eval_count": 40,
                "eval_count": 10,
            },
        )

    monkeypatch.setattr(provider, "wire", response)
    http = httpx.Client(transport=httpx.MockTransport(http_reply), trust_env=False)
    request.addfinalizer(http.close)
    monkeypatch.setattr(routed.gateway, "http_client", http)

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
    policy_path = tmp_path / "runtime-policy.json"
    runtime_policy = canonical_json(routed.policy.to_dict())
    policy_path.write_text(runtime_policy, encoding="utf-8")
    registration = rechecks.Registration(
        anchor, UUID(current["baseline_review_id"]), current["epoch"], root, pin, 512
    )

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
    policy_path.write_text(canonical_json(local_policy.to_dict()), encoding="utf-8")
    with pytest.raises(InvalidInputError, match="admitted Home route"):
        poll()
    assert fixture_replies == [] and foreground_calls == [incumbent.model] * 5
    policy_path.write_text(runtime_policy, encoding="utf-8")
    result = poll()
    assert result["status"] == "completed" and result["claims"] == 1
    assert sorted(fixture_replies) == sorted(rule.model for rule in local_policy.rules)
    assert foreground_calls == [incumbent.model] * 5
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
