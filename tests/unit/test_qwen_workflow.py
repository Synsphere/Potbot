"""Exercise the model-specific workflow through ordinary provider admission."""

from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from potbot.controller import model_route_bindings
from potbot.domain.errors import RevisionConflictError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import ModelTarget, RoleCase, prompt_for_case
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.checked_synthesis_bench import (
    FACT_GRADER,
    QWEN_WORKFLOW_PREPARED,
    QWEN_WORKFLOW_WRAPPED,
    compile_checked,
)
from potbot.models import hosted_gateway
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.prompt_compiler import (
    CHECKED_FACTS_PREPARED,
    REASONING_PACKET_PREFIX,
    compile_reasoning_prompt,
)
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body, ollama_cpu_events
from potbot.models.qwen_workflow import (
    QWEN_WORKFLOW_VARIANT,
    SMALL_QWEN_MODELS,
    compact_qwen_packet,
)
from potbot.models.reasoning_fact_check import verify_fact_answer
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec

_DIGEST = "a" * 64
_FACTS = {"kind": "counts", "labels": ["yes", "no"], "values": ["yes", "yes"]}
_CASE = RoleCase(
    "count-published",
    "synthesis",
    "Count each label in the current evidence.",
    FACT_GRADER,
    None,
    context={"atomic_kind": "verify_workflow_output", "answer_check": _FACTS},
)


@pytest.mark.parametrize("model", sorted(SMALL_QWEN_MODELS))
def test_normal_workflow_and_its_benchmark_send_the_same_prompt_and_api_settings(model):
    policy = HostedPolicy(
        rules=(RateRule("ollama", model, 0, 0, ("reasoning",), ollama_manifest_sha256=_DIGEST),)
    )
    selection = {"provider": "ollama", "model": model, "role": "reasoning"}
    baseline = compile_checked(model, _CASE, "checked_baseline")
    request, _, _ = policy.request(
        selection,
        {"prompt": baseline.user, "system": baseline.system, "max_output_tokens": 128},
        output_spec=baseline.output_spec,
    )
    assert request.prompt != baseline.user
    target = ModelTarget(
        model,
        model,
        "loopback_ollama_v1",
        ("synthesis",),
        "sha256:" + _DIGEST,
        base_url="http://127.0.0.1:11439/api",
        max_output_tokens=128,
    )
    payloads = []

    def send(request):
        if request.url.path == "/api/chat":
            payloads.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "model": model,
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": '{"counts":{"yes":2,"no":0}}'},
                    "prompt_eval_count": 302,
                    "eval_count": 16,
                },
            )
        return httpx.Response(
            200,
            json={
                "models": [{"name": model, "digest": _DIGEST, "size_vram": 0}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        list(ollama_cpu_events(client, request, lambda: False))
        transport = BenchmarkTransport(http_client=client)
        for arm in (QWEN_WORKFLOW_VARIANT, QWEN_WORKFLOW_WRAPPED):
            assert transport.request(target, prompt_for_case(model, _CASE, arm)).text
    production, replicated, wrapped = payloads
    assert production == replicated and replicated["messages"] != wrapped.pop("messages")
    assert {name: data for name, data in replicated.items() if name != "messages"} == wrapped
    assert production["think"] is False and production["options"] == {
        "temperature": 0.0,
        "seed": 0,
        "num_ctx": 8192,
        "num_gpu": 0,
        "num_thread": 1,
        "num_predict": 128,
    }
    assert production["format"] == baseline.output_spec.schema()
    assert production["messages"][0]["content"] == baseline.system


@pytest.mark.parametrize(
    ("check", "answer", "wrong"),
    [
        (_FACTS, {"counts": {"yes": 2, "no": 0}}, {"counts": {"yes": 1, "no": 1}}),
        (
            {
                "kind": "minimum_cost",
                "minimum_capacity": 32,
                "records": [
                    {"id": "cheap", "capacity": 31, "cost": 1},
                    {"id": "later", "capacity": 64, "cost": 8},
                    {"id": "first", "capacity": 32, "cost": 8},
                ],
            },
            {"record_id": "first", "capacity": 32, "cost": 8},
            {"record_id": "cheap", "capacity": 31, "cost": 1},
        ),
    ],
)
def test_prepared_workflow_uses_frozen_facts_and_the_normal_provider_payload(check, answer, wrong):
    from dataclasses import replace

    model = "qwen3.5:0.8b"
    case = replace(_CASE, context={"atomic_kind": "verify_workflow_output", "answer_check": check})
    recipe = {
        "schema": "potbot-route-prompt-recipe/v1",
        "model": model,
        "role": "synthesizer",
        "variant": ROLE_SCHEMA_VARIANT,
        "output_contract": "json_object_v1",
        "context_profile": CHECKED_FACTS_PREPARED,
    }
    # The compiler prepares its own answer from the checked source facts.
    facts = {
        "task": case.task,
        "constraints": [],
        "evidence": [],
        "context": {"answer_check": check, "prepared_answer": wrong},
    }
    selection = {"provider": "ollama", "model": model, "role": "reasoning"}
    raw_request = {
        "job_type": "model.generate",
        "episode_id": str(uuid4()),
        "input": {"max_output_tokens": 128},
        "selected_models": [selection],
    }
    compiled, digest = model_route_bindings.compile_route_request(
        recipe, facts, raw_request, fill=True
    )
    assert model_route_bindings.compile_route_request(recipe, facts, compiled) == (compiled, digest)
    encoded = compiled["input"]["prompt"].removeprefix(REASONING_PACKET_PREFIX)
    assert json.loads(encoded)["context"] == {"prepared_answer": answer}
    assert facts["context"]["answer_check"] == check

    policy = HostedPolicy(
        rules=(RateRule("ollama", model, 0, 0, ("reasoning",), ollama_manifest_sha256=_DIGEST),)
    )
    spec = ReasoningOutputSpec.from_context("synthesizer", facts["context"])
    production, _, _ = policy.request(selection, compiled["input"], output_spec=spec)
    bench = prompt_for_case(model, case, QWEN_WORKFLOW_PREPARED)
    assert production.prompt == bench.user and production.system == bench.system
    assert spec.fingerprint == bench.output_spec.fingerprint
    assert ollama_cpu_chat_body(production)["format"] == spec.schema()
    assert verify_fact_answer(check, canonical_json(answer)) == answer
    with pytest.raises(StateMismatchError):
        verify_fact_answer(check, canonical_json(wrong))


def test_qwen_compaction_preserves_multiline_task_untrusted_quotes_and_operator_constraints():
    model = "qwen3.5:0.8b"
    packet = compile_reasoning_prompt(
        model=model,
        role="synthesizer",
        task="Check the cafÃ©.\nKeep the answer brief.",
        evidence=({"id": "record", "quote": 'Text with "quotes" and a line\nbreak.'},),
        constraints=("Use the frozen IDs.",),
        context={"operator_constraints": ["Reject unsupported sources."]},
    )
    compact = compact_qwen_packet(model, packet.user)
    original = json.loads(packet.user.removeprefix(REASONING_PACKET_PREFIX))
    task, data = compact.removeprefix("Task (JSON string)\n").split("\nInput data (JSON)\n")
    assert json.loads(task) == original.pop("task")
    assert json.loads(data) == original
    assert len(compact.encode()) < len(packet.user.encode())
    assert compact_qwen_packet(model, compact) == compact
    assert compact_qwen_packet("unrelated", packet.user) == packet.user
    free_text = "Summarise this evidence in a single paragraph."
    assert compact_qwen_packet(model, free_text) == free_text
    lookalike = REASONING_PACKET_PREFIX + canonical_json(
        {
            "task": {"other": "instruction"},
            "constraints": [],
            "evidence": [],
            "context": {},
        }
    )
    assert compact_qwen_packet(model, lookalike) == lookalike


@pytest.mark.parametrize("matching_history", [True, False])
def test_gateway_reads_its_legacy_request_without_dispatching(monkeypatch, matching_history):
    model = "qwen2.5-coder:1.5b"
    policy = HostedPolicy(
        rules=(RateRule("ollama", model, 0, 0, ("reasoning",), ollama_manifest_sha256=_DIGEST),)
    )
    baseline = compile_checked(model, _CASE, "checked_baseline")
    selection = {"provider": "ollama", "model": model, "role": "reasoning"}
    actor = SimpleNamespace(workspace_id=uuid4(), principal_id=uuid4())
    lease = SimpleNamespace(
        selected_models=(selection,),
        job_id=uuid4(),
        operation_check_id=uuid4(),
        contract_revision_id=uuid4(),
        input={"prompt": baseline.user, "system": baseline.system},
    )
    spec = baseline.output_spec
    original, allowance, _ = policy.request(
        selection,
        lease.input,
        output_spec=spec,
        legacy_qwen_packet=True,
    )
    old_hash = content_hash(
        {
            "generation": original.to_dict(),
            "role": "reasoning",
            "contract_revision_id": str(lease.contract_revision_id),
            "input_token_allowance": allowance,
            "input_accounting": "conservative_byte_estimate",
        }
    )
    stored = {"status": "completed"}
    row = {
        "request_hash": old_hash if matching_history else "f" * 64,
        "policy_hash": policy.fingerprint,
        "status": "completed",
        "result": stored,
    }

    def only_read_history(statement, _args):
        assert statement.startswith("SELECT r.request_hash")
        return SimpleNamespace(fetchone=lambda: row)

    database = SimpleNamespace(
        transaction=lambda _: nullcontext(SimpleNamespace(execute=only_read_history)),
    )
    gateway = hosted_gateway.HostedInferenceGateway(
        database, policy, lambda _: pytest.fail("credential")
    )
    monkeypatch.setattr(gateway, "_lock", lambda *_: nullcontext())
    monkeypatch.setattr(
        gateway.jobs, "operation_check", lambda *_: {"result": {"operation_check": {}}}
    )
    monkeypatch.setattr(model_route_bindings, "checked_output_spec", lambda *_a, **_kw: spec)
    monkeypatch.setattr(
        hosted_gateway,
        "parse_check_report",
        lambda _: {"bindings": {"modelOutputSchemaSha256": spec.fingerprint}},
    )

    def existing_result():
        return gateway.generate(
            actor,
            lease,
            0,
            on_delta=lambda _: pytest.fail("generation"),
            cancelled=lambda: False,
        )

    if matching_history:
        assert existing_result() == stored
    else:
        with pytest.raises(RevisionConflictError, match="frozen request"):
            existing_result()
