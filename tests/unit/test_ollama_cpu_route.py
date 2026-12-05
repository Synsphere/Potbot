"""Exercise the local generation boundary with a deterministic HTTP fixture."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.prompt_compiler import CHECKED_FACTS_ONLY, compile_reasoning_prompt
from potbot.models.providers.client import HostedProviderClient
from potbot.models.providers.contracts import ProviderAPIError
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec

PIN = "1" * 64
SELECTION = {"provider": "ollama", "model": "tiny:latest", "role": "reasoning"}
POLICY = HostedPolicy(rules=(RateRule("ollama", "tiny:latest", 0, 0, ("reasoning",), None, PIN),))


@pytest.mark.parametrize(
    ("fault", "calls", "dispatched"),
    [
        (None, ["/api/tags", "/api/chat", "/api/ps"], None),
        ("manifest", ["/api/tags"], False),
        ("inventory", ["/api/tags"], False),
        ("vram", ["/api/tags", "/api/chat", "/api/ps"], True),
    ],
)
def test_local_generation_checks_pin_context_and_cpu_residency(fault, calls, dispatched):
    observed = []
    spec = ReasoningOutputSpec("hypothesis_generator")
    request, _, rule = POLICY.request(
        SELECTION, {"prompt": "Compare source facts", "max_output_tokens": 32}, output_spec=spec
    )

    def adapter(incoming):
        assert incoming.url.host == "127.0.0.1" and incoming.url.port == 11438
        assert "authorization" not in incoming.headers
        path = incoming.url.path
        observed.append(path)
        if path == "/api/chat":
            payload = json.loads(incoming.content)
            assert payload["format"] == spec.schema()
            assert payload["options"]["num_gpu"] == 0 and payload["options"]["num_thread"] == 1
            assert payload["stream"] is False and payload["think"] is False
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "model": "tiny:latest",
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": "{}"},
                    "prompt_eval_count": 11,
                    "eval_count": 2,
                },
            )
        if fault == "inventory":
            return httpx.Response(200, content=b"{}{}")
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "tiny:latest",
                        "digest": "2" * 64 if fault == "manifest" else PIN,
                        "size_vram": 1 if fault == "vram" else 0,
                    }
                ]
            },
        )

    def forbid_credential(_name):
        pytest.fail("Local inference must not resolve a provider credential")

    with httpx.Client(transport=httpx.MockTransport(adapter)) as http:
        client = HostedProviderClient(
            forbid_credential, http_client=http, authorize=POLICY.authorize
        )
        if fault is None:
            output, completed = client.stream(request, uuid4())
            assert output.text == "{}"
            assert completed.finish_reason == "stop" and completed.usage.total_tokens == 13
            assert rule.charge(11, 2) == 0
        else:
            with pytest.raises(ProviderAPIError) as error:
                list(client.stream(request, uuid4()))
            assert error.value.dispatched is dispatched
    assert observed == calls


def test_local_rules_do_not_enable_hosted_disclosure_or_mutable_tags():
    loaded = HostedPolicy.from_dict(POLICY.to_dict())
    assert loaded.fingerprint == POLICY.fingerprint
    request, _, rule = loaded.request(SELECTION, {"prompt": "Local research"})
    with pytest.raises(ScopeDeniedError):
        loaded.authorize(replace(request, ollama_manifest_sha256="2" * 64))
    with pytest.raises(InvalidInputError):
        replace(rule, model="*")
    with pytest.raises(ScopeDeniedError):
        replace(loaded, rules=(RateRule("openai", "paid", 1, 1),)).request(
            {"provider": "openai", "model": "paid", "role": "reasoning"}, {"prompt": "private"}
        )


def test_short_context_retains_frozen_answer_sources_and_operator_constraints():
    source = {"url": "https://example.test/source", "quote": "One reported result."}
    answer = {"kind": "counts", "labels": ["open", "closed"], "values": ["open"]}
    steering = ["Keep exact source wording."]
    args = {
        "model": "tiny:latest",
        "role": "synthesizer",
        "task": "Count each label.",
        "evidence": (source,),
        "constraints": ("Use the supplied facts.",),
        "context": {
            "answer_check": answer,
            "branches": ["An intermediate branch."],
            "critiques": ["An intermediate critique."],
            "operator_constraints": steering,
        },
        "variant": ROLE_SCHEMA_VARIANT,
        "output_contract": "json_object_v1",
    }
    empty_context = compile_reasoning_prompt(
        **(args | {"context": {}}), context_profile=CHECKED_FACTS_ONLY
    )
    assert empty_context.prompt_version == CHECKED_FACTS_ONLY
    ordinary = compile_reasoning_prompt(**args)
    focused = compile_reasoning_prompt(**args, context_profile=CHECKED_FACTS_ONLY)
    packet = json.loads(focused.user.split("\n", 1)[1])
    assert len(focused.user) < len(ordinary.user) and focused.identity != ordinary.identity
    assert packet["context"] == {"answer_check": answer, "operator_constraints": steering}
    assert packet["constraints"] == ["Use the supplied facts."] and packet["evidence"] == [source]
    assert "context.operator_constraints" in focused.system
