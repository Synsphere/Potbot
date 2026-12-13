"""Integer repair constraints are opt-in, label-blind and independently checked."""

import json
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    IntegerRepairPrompt,
    ModelTarget,
    RoleCase,
    observe_case,
    prompt_for_case,
)
from potbot.evaluation.agentic_ollama_transport import generate_ollama
from potbot.evaluation.constant_repairs import constant_repairs
from potbot.evaluation.verified_cascade import run_verified_cascade

VARIANT = "integer_repair_v1"


def worker(tier, byte):
    return ModelTarget(
        tier,
        f"test:{tier}",
        "loopback_ollama_v1",
        ("coding",),
        "sha256:" + byte * 64,
        base_url="http://127.0.0.1:11435/api",
        max_output_tokens=48,
        tier=tier,
    )


def test_wire_constraint_changes_no_text_and_does_not_repair_the_raw_reply():
    model = worker("micro", "a")
    case = constant_repairs()[0][0]
    control = prompt_for_case(model.model, case, "generic")
    numeric = prompt_for_case(model.model, case, VARIANT)
    assert isinstance(numeric, IntegerRepairPrompt)
    assert numeric.identity != control.identity
    assert numeric == prompt_for_case(model.model, replace(case, expected="unseen"), VARIANT)
    requests = []

    def handler(request):
        if request.url.path != "/api/chat":
            return httpx.Response(200, json={"models": [{"name": model.model, "digest": "a" * 64}]})
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": model.model,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "N = 60"},
                "prompt_eval_count": 120,
                "eval_count": 4,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for prompt in (control, numeric):
            assert generate_ollama(model, prompt, client).text == "N = 60"
        for bad in (worker("small", "b"), replace(model, roles=("triage",))):
            with pytest.raises(InvalidInputError):
                generate_ollama(bad, numeric, client)
    assert len(requests) == 2
    assert requests[1].pop("format") == {"type": "integer", "minimum": 0, "maximum": 256}
    assert "format" not in requests[0] and requests[0] == requests[1]
    assert requests[0]["options"]["num_predict"] == 48


@pytest.mark.parametrize("problem", ["triage", "holdout", "grader", "target", "backend"])
def test_invalid_integer_request_rejected_before_transport(problem):
    case = constant_repairs()[0][0]
    model = worker("micro", "a")
    if problem == "triage":
        case = replace(case, role="triage")
    elif problem == "holdout":
        case = replace(case, split="holdout")
    elif problem == "grader":
        case = replace(case, grader="json_subset", expected={})
    elif problem == "backend":
        model = replace(model, backend="loopback_openai", base_url="http://127.0.0.1:8000/v1")
    else:
        model = replace(model, roles=("triage",))
    with pytest.raises(InvalidInputError):
        observe_case(model=model, case=case, variant=VARIANT, trial=1, generate=pytest.fail)


@pytest.mark.parametrize(
    ("text", "stop"),
    [
        ("59", "stop"),
        ("60", "length"),
        ("060", "stop"),
        ("60.0", "stop"),
        ('"60"', "stop"),
        ("60\n61", "stop"),
        ("60 seconds", "stop"),
        ("257", "stop"),
    ],
)
def test_only_declared_numeric_inputs_are_constrained_through_escalation(text, stop):
    cases, checks = constant_repairs()
    number = cases[0]
    # A numeric-looking reference must never opt a task into constrained decoding.
    control = RoleCase("control", "coding", "Reply with a digit", "exact_text", "7", "development")
    replies = iter([(text, stop), ("7", "stop"), (" \n60\n", "stop")])
    prompts = []
    rows = []

    def generate(m, prompt):
        prompts.append(prompt)
        answer, reason = next(replies)
        return Generation(answer, 8, 6, 2, None, m.model, "ollama-native-v1-" + reason)

    result = run_verified_cascade(
        workers=[worker("micro", "a"), worker("small", "b")],
        cases=[number, control],
        integer_inputs={number.input_digest},
        verifiers={
            number.input_digest: checks[number.input_digest],
            control.input_digest: "7".__eq__,
        },
        generate=generate,
        record=rows.append,
        max_calls=4,
    )
    assert [isinstance(p, IntegerRepairPrompt) for p in prompts] == [True, False, True]
    assert [r.variant for r in rows] == [VARIANT, "generic", VARIANT]
    assert [a["variant"] for a in result["attempts"]] == [r.variant for r in rows]
    assert result["accepted"] == {control.id: "micro", number.id: "small"}
    assert result["escalations"] == 1 and result["tokens"] == 24


def test_stale_numeric_binding_stops_before_dispatch():
    cases, checks = constant_repairs()
    with pytest.raises(InvalidInputError):
        run_verified_cascade(
            workers=[worker("micro", "a"), worker("small", "b")],
            cases=cases,
            integer_inputs={replace(cases[0], task="stale").input_digest},
            verifiers=checks,
            generate=pytest.fail,
            record=pytest.fail,
            max_calls=24,
        )
