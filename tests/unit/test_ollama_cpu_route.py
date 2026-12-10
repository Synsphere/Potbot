"""Exercise the local generation boundary with a deterministic HTTP fixture."""

import json
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.prompt_compiler import CHECKED_FACTS_ONLY, compile_reasoning_prompt
from potbot.models.providers import ollama_cpu
from potbot.models.providers.client import HostedProviderClient
from potbot.models.providers.contracts import ProviderAPIError
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec

PIN = "1" * 64
SELECTION = {"provider": "ollama", "model": "tiny:latest", "role": "reasoning"}
POLICY = HostedPolicy(rules=(RateRule("ollama", "tiny:latest", 0, 0, ("reasoning",), None, PIN),))


@pytest.mark.parametrize(
    ("fault", "calls", "dispatched"),
    [
        (None, ["/api/tags", "/api/ps", "/api/chat", "/api/ps"], None),
        ("manifest", ["/api/tags"], False),
        ("inventory", ["/api/tags"], False),
        ("vram", ["/api/tags", "/api/ps"], False),
        ("vram_after_send", ["/api/tags", "/api/ps", "/api/chat", "/api/ps"], True),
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
                        "size_vram": int(
                            fault == "vram"
                            or (fault == "vram_after_send" and "/api/chat" in observed)
                        ),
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


@pytest.mark.parametrize(
    ("load_seconds", "load_has_output", "expected_error"),
    [
        (670.0, False, None),
        (670.0, True, "invalid_local_model_load"),
        (781.0, False, "deadline_exceeded"),
    ],
)
def test_cold_load_precedes_dispatch_and_generation_deadline(
    monkeypatch, load_seconds, load_has_output, expected_error
):
    clock = [100.0]
    monkeypatch.setattr(ollama_cpu, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    requests = []
    resident = False
    dispatches = []
    request, _, _ = POLICY.request(
        SELECTION, {"prompt": "Reviewed research facts", "timeout_seconds": 30}
    )

    def adapter(incoming):
        nonlocal resident
        path = incoming.url.path
        entry = {"name": SELECTION["model"], "digest": PIN, "size_vram": 0}
        if path != "/api/chat":
            requests.append(path)
            models = [entry] if path == "/api/tags" or resident else []
            return httpx.Response(200, json={"models": models})

        body = json.loads(incoming.content)
        assert body["options"]["num_gpu"] == 0 and body["options"]["num_thread"] == 1
        if not body["messages"]:
            assert "format" not in body
            requests.append("load")
            assert not dispatches
            clock[0] += load_seconds
            resident = True
            return httpx.Response(
                200,
                json={
                    "model": SELECTION["model"],
                    "done": True,
                    "done_reason": "load",
                    "eval_count": int(load_has_output),
                },
            )

        requests.append("prompt")
        assert resident and dispatches == [100.0 + load_seconds]
        assert body["messages"] == [{"role": "user", "content": "Reviewed research facts"}]
        clock[0] += 12.0
        return httpx.Response(
            200,
            json={
                "model": SELECTION["model"],
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "Supported"},
                "prompt_eval_count": 10,
                "eval_count": 2,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(adapter)) as http:
        client = HostedProviderClient(lambda _: "", http_client=http, authorize=POLICY.authorize)
        result = client.stream(
            request, uuid4(), before_dispatch=lambda: dispatches.append(clock[0])
        )
        if expected_error:
            with pytest.raises(ProviderAPIError) as error:
                list(result)
            assert not error.value.dispatched
            assert error.value.provider_error_code == expected_error
            assert not dispatches
            assert requests == ["/api/tags", "/api/ps", "load"]
        else:
            text, completed = result
            assert text.text == "Supported" and completed.usage.total_tokens == 12
            assert requests == [
                "/api/tags",
                "/api/ps",
                "load",
                "/api/tags",
                "/api/ps",
                "prompt",
                "/api/ps",
            ]


def test_local_registry_retries_transient_read_errors_without_loading(monkeypatch):
    monkeypatch.setattr(
        ollama_cpu, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _: None)
    )
    request, _, _ = POLICY.request(SELECTION, {"prompt": "Local research"})
    calls = []

    def adapter(incoming):
        calls.append((incoming.method, incoming.url.path))
        if len(calls) == 1:
            raise httpx.ReadTimeout("registry read expired", request=incoming)
        if len(calls) == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"models": [{"name": SELECTION["model"], "digest": PIN}]})

    with httpx.Client(transport=httpx.MockTransport(adapter)) as http:
        client = HostedProviderClient(lambda _: "", http_client=http, authorize=POLICY.authorize)
        client.check_local_model(request)
    assert calls == [("GET", "/api/tags")] * 3


def test_local_registry_recovers_when_both_reads_exceed_nine_seconds(monkeypatch):
    clock = [100.0]

    def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr(
        ollama_cpu,
        "time",
        SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep),
    )
    request, _, _ = POLICY.request(SELECTION, {"prompt": "Local research"})
    calls = []

    def adapter(incoming):
        calls.append((incoming.method, incoming.url.path))
        first = len(calls) == 1
        duration = 13.9 if first else 10.6
        allowed = incoming.extensions["timeout"]["read"]
        clock[0] += min(duration, allowed)
        if duration > allowed:
            raise httpx.ReadTimeout("registry read expired", request=incoming)
        if first:
            return httpx.Response(500)
        return httpx.Response(200, json={"models": [{"name": SELECTION["model"], "digest": PIN}]})

    with httpx.Client(transport=httpx.MockTransport(adapter)) as http:
        client = HostedProviderClient(lambda _: "", http_client=http, authorize=POLICY.authorize)
        client.check_local_model(request)
    assert calls == [("GET", "/api/tags")] * 2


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
