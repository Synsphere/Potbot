from types import SimpleNamespace

import pytest

from potbot.api.openai_compat import CompatibilityError, OpenAICompatibility
from potbot.domain.model_specialization import (
    MODEL_ROLES,
    SPECIALIST_ROLES,
    virtual_model,
    virtual_role,
)
from potbot.evaluation.routing_evidence import Settings
from potbot.evaluation.routing_probes import LEVELS, probe
from potbot.models.hosted_policy import HostedPolicy, RateRule


@pytest.mark.parametrize("role", MODEL_ROLES)
def test_role_alias_roundtrip(role):
    assert virtual_role(virtual_model(role)) == role


@pytest.mark.parametrize("role", SPECIALIST_ROLES)
@pytest.mark.parametrize("level", LEVELS)
def test_specialist_probes_are_exact_and_distinct(role, level):
    import json

    cases = [probe(role, level, i) for i in range(24)]
    assert len({case.prompt for case in cases}) == 24
    for case in cases:
        assert case.accepts(json.dumps(case.structured))
        assert not case.accepts(json.dumps({"answer": case.expected + 1}))
        assert not case.accepts(json.dumps({"answer": case.expected, "extra": 1}))


def engine_with_responses(responses):
    engine = object.__new__(OpenAICompatibility)
    events = []
    engine.log = SimpleNamespace(emit=lambda *a, **kw: events.append((a, kw)))
    remaining = iter(responses)
    calls = []

    def invoke(route, *args):
        calls.append(route["model"])
        response = next(remaining)
        if isinstance(response, Exception):
            raise response
        return response, {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}, "stop"

    engine._invoke = invoke
    return engine, events, calls


def test_invalid_completed_response_falls_back_without_publishing_it():
    engine, events, calls = engine_with_responses(["wrong", '{"answer":7}'])
    routes = [{"provider": "ollama", "model": "tiny"}, {"provider": "gemini", "model": "large"}]
    published = []
    text, usage, finish, invocations, provider = engine._validated_candidates(
        routes, "", "test", {"response_format": "json_object"}, published.append, "run", None
    )
    assert calls == ["tiny", "large"]
    assert published == ['{"answer":7}']
    assert usage["total_tokens"] == 10
    assert (text, finish, invocations, provider) == ('{"answer":7}', "stop", 2, "gemini")
    assert len(events) == 1


def test_uncertain_dispatch_does_not_retry():
    engine, _, calls = engine_with_responses([RuntimeError("connection lost")])
    with pytest.raises(RuntimeError, match="connection lost"):
        engine._validated_candidates(
            [{"provider": "ollama", "model": "tiny"}, {"provider": "ollama", "model": "large"}],
            "",
            "test",
            {},
            lambda _: None,
            "run",
            None,
        )
    assert calls == ["tiny"]


def test_no_valid_candidates_fails_closed():
    engine, _, _ = engine_with_responses(["", "bad"])
    with pytest.raises(CompatibilityError):
        engine._validated_candidates(
            [{"provider": "ollama", "model": "tiny"}, {"provider": "ollama", "model": "large"}],
            "",
            "test",
            {"response_format": "json_object"},
            lambda _: pytest.fail("published"),
            "run",
            None,
        )


def test_new_role_grants_are_explicit_and_opt_in():
    assert not Settings().specialized_routing
    rule = RateRule("ollama", "test:latest", 0, 0, ("evaluation",), None, "a" * 64)
    policy = HostedPolicy(True, (rule,))
    assert policy.rule("ollama", "test:latest", "evaluation") == rule
    from potbot.domain.errors import ScopeDeniedError

    with pytest.raises(ScopeDeniedError):
        policy.rule("ollama", "test:latest", "coding")
