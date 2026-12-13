"""Constrained local selectors keep the generic control and strict grading."""

import json
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    SelectorPrompt,
    observe_case,
    prompt_for_case,
    rubric_score,
)
from potbot.evaluation.agentic_ollama_transport import generate_ollama
from potbot.evaluation.routing_replay import replay_routes
from potbot.evaluation.selector_profiles import profile_packets
from potbot.evaluation.selector_trial import selector_packet

VARIANT = "selector_json_v1"
QUESTION = RoleCase("fresh", "coding", "Which fix?", "exact_text", "hidden", "development")
PANEL = [("tiny", "tiny:1", "micro"), ("coder", "code:2", "small"), ("big", "big:3", "large")]


def target(name, model, tier):
    return ModelTarget(
        name,
        model,
        "loopback_ollama_v1",
        ("coding", "triage"),
        "sha256:" + "a" * 64,
        base_url="http://127.0.0.1:11435/api",
        tier=tier,
    )


def test_ollama_constrains_only_selector_and_preserves_raw_reply():
    calls = []
    model = target(*PANEL[0])
    packet = selector_packet(QUESTION, PANEL)
    raw = '{"model_id":"not-on-panel"}'

    def handler(request):
        if request.url.path != "/api/chat":
            return httpx.Response(200, json={"models": [{"name": model.model, "digest": "a" * 64}]})
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": model.model,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": raw},
                "prompt_eval_count": 30,
                "eval_count": 10,
            },
        )

    control = prompt_for_case(model.model, packet, "generic")
    constrained = prompt_for_case(model.model, packet, VARIANT)
    assert isinstance(constrained, SelectorPrompt)
    assert constrained.identity != control.identity
    assert "hidden" not in constrained.user
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for prompt in (control, constrained):
            assert generate_ollama(model, prompt, client).text == raw
        with pytest.raises(InvalidInputError):
            generate_ollama(target(*PANEL[1]), constrained, client)
    assert len(calls) == 2
    assert calls[1].pop("format") == {
        "type": "object",
        "properties": {"model_id": {"type": "string", "enum": ["tiny", "coder", "big"]}},
        "required": ["model_id"],
        "additionalProperties": False,
    }
    assert "format" not in calls[0] and calls[0] == calls[1]


@pytest.mark.parametrize(
    ("text", "score"),
    [
        (' {"model_id":"coder"}\n', 1),
        ('{"model_id":"code:2"}', 0),
        ('{"model_id":"tiny","model_id":"tiny"}', 0),
        ('{"model_id":"tiny","extra":true}', 0),
        ('{"model_id":null}', 0),
        ('{"model_id":["tiny"]}', 0),
        ('{"model_id":"tiny"}\nthanks', 0),
        ('```json\n{"model_id":"tiny"}\n```', 0),
    ],
)
def test_grade_requires_one_exact_worker_id(text, score):
    assert rubric_score(selector_packet(QUESTION, PANEL), text, variant=VARIANT) == score


@pytest.mark.parametrize("ids", [[], ["one"], ["one", "one"], [1, "two"], ["x y", "two"]])
def test_reject_malformed_panel_before_dispatch(ids):
    packet = selector_packet(QUESTION, PANEL)
    packet.context["preference_order"] = [{"model_id": i} for i in ids]
    with pytest.raises(InvalidInputError):
        observe_case(
            model=target(*PANEL[0]), case=packet, variant=VARIANT, trial=1, generate=pytest.fail
        )


def test_constrained_replay_binds_selector_identity_and_charges_invalid_choices():
    models = [target(*row) for row in PANEL]
    prior = replace(QUESTION, id="before", task="Earlier question")

    def record(model, case, text):
        return observe_case(
            model=model,
            case=case,
            variant=VARIANT if case.role == "triage" else "generic",
            trial=1,
            generate=lambda t, p: Generation(text, 5, 3, 1, None, t.model),
            retain_response=True,
        )

    history = [record(m, prior, "hidden") for m in models]
    plain, profile = profile_packets(QUESTION, models, [prior], history)
    calls = [
        record(m, case, text)
        for m in models
        for case, text in (
            (QUESTION, "hidden"),
            (plain, '{"model_id":"tiny"}'),
            (profile, '{"model_id":"other"}'),
        )
    ]
    args = (models, [prior], history, [QUESTION], calls)
    loads = {m.id: 20 for m in models}
    with pytest.raises(InvalidInputError):
        replay_routes(*args, load_ms=loads)
    report = replay_routes(*args, load_ms=loads, selector_variant=VARIANT)
    assert not report["automatically_promoted"] and report["threshold"]["withheld"] == 1
    for row in report["strategies"].values():
        assert row["plain"]["correct"] == 1 and row["plain"]["tokens"] == 8
        assert row["profile"]["invalid"] == 1 and row["profile"]["tokens"] == 4
    calls[1] = replace(calls[1], prompt_sha256=prompt_for_case("tiny:1", plain, "generic").identity)
    with pytest.raises(InvalidInputError):
        replay_routes(*args, load_ms=loads, selector_variant=VARIANT)
