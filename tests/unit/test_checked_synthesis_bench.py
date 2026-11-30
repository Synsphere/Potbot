"""The ordinary fact grader and both checked prompts on a paired benchmark."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_experiments import audit_atomic_experiment, freeze_atomic_experiment
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    observe_case,
    prompt_for_case,
    rubric_score,
)
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.checked_synthesis_bench import (
    CHECKED_ARMS,
    CHECKED_TRANSPORT,
    CheckedPrompt,
    development_suite,
)
from potbot.models.prompt_compiler import CHECKED_STEP_FEEDBACK, compile_reasoning_prompt
from potbot.models.reasoning_schema import ROLE_SCHEMA_VARIANT, ReasoningOutputSpec

FACTS = {"kind": "counts", "labels": ["live", "held"], "values": ["live", "live"]}
GOOD = '{"counts":{"live":2,"held":0}}'
BAD = '{"counts":{"live":0,"held":2}}'
EVIDENCE = dict.fromkeys(
    ("candidate_package", "gold_review", "dataset_card", "deployment_bindings", "review_bundle")
)


def setup():
    suite = RoleSuite.from_dict(development_suite(FACTS))
    model = ModelTarget(
        "tiny",
        "tiny",
        "loopback_openai",
        ("synthesis",),
        "test-revision",
        base_url="http://127.0.0.1:9999/v1",
    )
    return suite, model


@pytest.mark.parametrize("arm", CHECKED_ARMS)
def test_matches_ordinary_prompt_schema_and_grader(arm):
    suite, model = setup()
    case = suite.cases[0]
    packet = prompt_for_case(model.model, case, arm)
    assert isinstance(packet, CheckedPrompt)
    context = {"answer_check": FACTS}
    if arm == "checked_feedback":
        context["checked_step_focus"] = "counts"
    ordinary = compile_reasoning_prompt(
        model=model.model,
        role="synthesizer",
        task=case.task,
        variant=ROLE_SCHEMA_VARIANT,
        output_contract="json_object_v1",
        context=context,
        context_profile=CHECKED_STEP_FEEDBACK,
    )
    assert (packet.identity, packet.system, packet.user) == (
        ordinary.identity,
        ordinary.system,
        ordinary.user,
    )
    assert packet.output_spec == ReasoningOutputSpec.from_context("synthesizer", context)
    assert "atomic_kind" not in packet.user and "expected" not in packet.user
    assert rubric_score(case, GOOD) == 1
    for reply in (
        BAD,
        '{"counts":{"live":true,"held":0}}',
        GOOD + GOOD,
        GOOD.replace('"held":0', '"held":0,"held":0'),
    ):
        assert rubric_score(case, reply) == 0


def test_rejects_leaked_fields_wrong_arms_shared_inputs_and_wrong_backend():
    suite, model = setup()
    case = suite.cases[0]
    with pytest.raises(InvalidInputError):
        replace(case, context=dict(case.context, answer=GOOD))
    with pytest.raises(InvalidInputError):
        replace(case, expected=GOOD)
    with pytest.raises(InvalidInputError):
        prompt_for_case("tiny", case, "generic")
    for group, targets, arms in (
        (suite, [model], ("checked_feedback",)),
        (
            RoleSuite("copy", (case, replace(case, id="copy", task="A reworded copy"))),
            [model],
            CHECKED_ARMS,
        ),
        (suite, [replace(model, backend="hosted", provider="openai", base_url=None)], CHECKED_ARMS),
        (
            RoleSuite("mixed", (case, RoleCase("label", "triage", "Label", "exact_text", "ok"))),
            [model],
            CHECKED_ARMS,
        ),
    ):
        with pytest.raises(InvalidInputError):
            freeze_atomic_experiment(
                group, targets, variants=arms, repeat=1, shuffle_seed=1, evidence=EVIDENCE
            )


def test_transport_uses_identical_schema_and_rejects_unfinished_or_unidentified_reply():
    suite, model = setup()
    captured = []
    values = [("stop", "tiny"), ("stop", "tiny"), ("length", "tiny"), ("stop", None)]

    def handle(req):
        payload = json.loads(req.content)
        captured.append(payload)
        finish, label = values.pop(0)
        return httpx.Response(
            200,
            json={
                "model": label,
                "choices": [
                    {"finish_reason": finish, "message": {"content": GOOD, "role": "assistant"}}
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        transport = BenchmarkTransport(http_client=client)
        for arm in CHECKED_ARMS:
            assert (
                transport.request(model, prompt_for_case(model.model, suite.cases[0], arm)).origin
                == CHECKED_TRANSPORT
            )
        for _ in range(2):
            with pytest.raises(InvalidInputError):
                transport.request(
                    model, prompt_for_case(model.model, suite.cases[0], CHECKED_ARMS[0])
                )
    first, second = captured[:2]
    assert (
        first["temperature"] == 0
        and first["seed"] == 42
        and first["max_tokens"] == model.max_output_tokens
    )
    assert first["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "potbot_fact_answer_v1",
            "strict": True,
            "schema": ReasoningOutputSpec.from_context(
                "synthesizer", {"answer_check": FACTS}
            ).schema(),
        },
    }
    assert {k: v for k, v in first.items() if k != "messages"} == {
        k: v for k, v in second.items() if k != "messages"
    }
    assert first["messages"] != second["messages"]


def test_paired_audit_regrades_repeats_and_keeps_unresolved_pairs():
    suite, model = setup()
    plan = freeze_atomic_experiment(
        suite, [model], variants=CHECKED_ARMS, repeat=5, shuffle_seed=1, evidence=EVIDENCE
    )
    rows = []
    outputs = [(GOOD, BAD), (BAD, GOOD), (GOOD, GOOD), (BAD, BAD), (None, GOOD)]
    for trial, pair in enumerate(outputs, 1):
        for arm, reply in zip(CHECKED_ARMS, pair, strict=True):
            if reply is None:
                continue

            def generate(target, prompt, reply=reply):
                return Generation(
                    reply, 15, 200, 20, returned_model=target.model, origin=CHECKED_TRANSPORT
                )

            rows.append(
                observe_case(
                    model=model,
                    case=suite.cases[0],
                    variant=arm,
                    trial=trial,
                    generate=generate,
                    retain_response=True,
                ).to_dict()
            )
    report = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "model_targets_sha256": plan["targets_sha256"],
        "experiment_plan_sha256": plan["plan_sha256"],
        "results": rows,
        "qualified": False,
        "auto_promoted": False,
    }
    audit = audit_atomic_experiment(plan, report, suite, [model], evidence=EVIDENCE)
    (cohort,) = audit["paired_checked_prompts"]
    assert (
        cohort["distinct_cases"],
        cohort["planned_pairs"],
        cohort["complete_pairs"],
        cohort["unresolved_pairs"],
    ) == (1, 5, 4, 1)
    assert [cohort[k] for k in ("both_pass", "both_fail", "cue_wins", "cue_regressions")] == [
        1,
        1,
        1,
        1,
    ]
    assert (
        cohort["paired_accuracy_delta"] == 0
        and cohort["complete_pair_arms"]["checked_feedback"]["input_tokens"] == 800
    )
    assert audit["missing_attempts"] == 1 and not audit["complete_for_analysis"]
    rows[0]["score"] = 0
    with pytest.raises(InvalidInputError):
        audit_atomic_experiment(plan, report, suite, [model], evidence=EVIDENCE)
