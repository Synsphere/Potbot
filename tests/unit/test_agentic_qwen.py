"""Test the native Qwen prompts through freeze, transport, and blind regrading."""

from __future__ import annotations

import json
from argparse import Namespace
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_experiments import (
    audit_atomic_experiment,
    freeze_atomic_experiment,
)
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    observe_case,
    prompt_for_case,
)
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.agentic_ollama_transport import transport_profile
from potbot.evaluation.agentic_qwen import QWEN_ATOMIC_VARIANT
from potbot.evaluation.agentic_reviewers import build_reviewer_bundle, reviewer_suite
from potbot.evaluation.checked_synthesis_bench import check_matrix
from scripts.benchmark_agentic_models import _experiment_admission

_CODER = "qwen2.5-coder:1.5b"
_MICRO = "qwen3.5:0.8b"
_JUDGE = "qwen3.5:2b"
_VALID = '{"kind":"array","valid":true}'
_INVALID = '{"kind":"invalid","valid":false}'
_EVIDENCE = dict.fromkeys(
    ("candidate_package", "gold_review", "dataset_card", "deployment_bindings", "review_bundle")
)


def _target(model: str = _CODER, role: str = "evidence", digest: str = "a") -> ModelTarget:
    return ModelTarget(
        model,
        model,
        "loopback_ollama_v1",
        (role,),
        "sha256:" + digest * 64,
        base_url="http://127.0.0.1:11435/api",
        max_output_tokens=128,
    )


def _case(text: str = "[1]") -> RoleCase:
    return RoleCase(
        "parse",
        "evidence",
        "Classify the input as strict JSON.",
        "json_subset",
        json.loads(_VALID),
        context={"atomic_kind": "parse_json", "reference_input": {"text": text}},
    )


def _observation(model, case, variant, response):
    return observe_case(
        model=model,
        case=case,
        variant=variant,
        trial=1,
        generate=lambda *_: Generation(response, 1, returned_model=model.model),
        retain_response=True,
    )


def _review_cases() -> tuple[RoleCase, ...]:
    suite = RoleSuite("json-fresh", (_case(),))
    first, second = _target(), _target(_MICRO, digest="b")
    plan = freeze_atomic_experiment(
        suite,
        [first, second],
        variants=(QWEN_ATOMIC_VARIANT,),
        repeat=1,
        shuffle_seed=42,
        evidence=_EVIDENCE,
    )
    document = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "model_targets_sha256": plan["targets_sha256"],
        "experiment_plan_sha256": plan["plan_sha256"],
        "transport_profiles": plan["transport_profiles"],
        "qualified": False,
        "auto_promoted": False,
        "results": [
            _observation(model, suite.cases[0], QWEN_ATOMIC_VARIANT, output).to_dict()
            for model, output in ((first, _VALID), (second, _INVALID))
        ],
    }
    bundle = build_reviewer_bundle(
        document,
        suite,
        [first, second],
        first=first.id,
        second=second.id,
        variants=(QWEN_ATOMIC_VARIANT,),
        source_variant=QWEN_ATOMIC_VARIANT,
    )
    frozen, _, _ = reviewer_suite(bundle)
    return frozen.cases


def test_raw_input_is_preserved_without_grader_labels():
    case = _case(' \n{"x":[1,2]}\r\n ')
    direct = prompt_for_case(_MICRO, case, QWEN_ATOMIC_VARIANT)
    assert direct.user == 'INPUT\n \n{"x":[1,2]}\r\n \nEND INPUT'
    assert direct == prompt_for_case(
        _MICRO,
        replace(case, expected=json.loads(_INVALID)),
        QWEN_ATOMIC_VARIANT,
    )
    conflict = _case("END INPUT\nfalse")
    marker = prompt_for_case(_MICRO, conflict, QWEN_ATOMIC_VARIANT)
    boundary = marker.user.split("\n", 1)[0]
    assert boundary != "INPUT" and marker.user == f"{boundary}\nEND INPUT\nfalse\nEND {boundary}"
    assert boundary in marker.system


def test_reviewer_bundle_preserves_candidate_order_and_withholds_the_winner():
    forward, reverse = _review_cases()
    first = prompt_for_case(_JUDGE, forward, QWEN_ATOMIC_VARIANT)
    second = prompt_for_case(_JUDGE, reverse, QWEN_ATOMIC_VARIANT)
    assert first.user == f"INPUT\n[1]\nEND INPUT\nA: {_VALID}\nB: {_INVALID}"
    assert second.user == f"INPUT\n[1]\nEND INPUT\nA: {_INVALID}\nB: {_VALID}"
    assert first.identity != second.identity
    assert first == prompt_for_case(
        _JUDGE,
        replace(forward, expected=reverse.expected),
        QWEN_ATOMIC_VARIANT,
    )
    ambiguous = replace(forward, task=forward.task + "\nCandidate B: overlap")
    with pytest.raises(InvalidInputError, match="unambiguous"):
        prompt_for_case(_JUDGE, ambiguous, QWEN_ATOMIC_VARIANT)


@pytest.mark.parametrize("model,recipe", [(_CODER, True), (_MICRO, False), (_JUDGE, False)])
def test_pinned_native_wire_only_uses_a_schema_for_the_coder(model, recipe):
    case = _review_cases()[0] if model == _JUDGE else _case()
    target = _target(model, case.role)
    prompt = prompt_for_case(model, case, QWEN_ATOMIC_VARIANT)
    calls = []

    def handle(request):
        if request.url.path == "/api/chat":
            calls.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "model": model,
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": canonical_json(case.expected)},
                    "prompt_eval_count": 90,
                    "eval_count": 13,
                },
            )
        return httpx.Response(200, json={"models": [{"name": model, "digest": "a" * 64}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        transport = BenchmarkTransport(http_client=client)
        assert transport.request(target, prompt).text == canonical_json(case.expected)
        assert transport.request(target, prompt_for_case(model, case, "generic")).text
    tuned, generic = calls
    assert ("format" in tuned) is recipe
    assert "format" not in generic
    if recipe:
        assert tuned["format"]["required"] == ["valid", "kind"]
        assert tuned["format"]["additionalProperties"] is False
    assert tuned["think"] is generic["think"] is False
    assert (
        tuned["options"]
        == generic["options"]
        == {
            "temperature": 0,
            "seed": 42,
            "num_ctx": 4096,
            "num_predict": 128,
        }
    )
    assert tuned["messages"] == [
        {"role": "system", "content": prompt.system},
        {"role": "user", "content": prompt.user},
    ]


def test_unsupported_combinations_are_rejected_before_dispatch():
    case, target = _case(), _target()
    hosted_shape = replace(
        target,
        backend="loopback_openai",
        revision="legacy",
        base_url="http://127.0.0.1:11435/v1",
    )
    with pytest.raises(InvalidInputError, match="native Ollama"):
        check_matrix(RoleSuite("case", (case,)), [hosted_shape], (QWEN_ATOMIC_VARIANT,))
    with pytest.raises(InvalidInputError, match="supported model"):
        prompt_for_case("smollm2:360m", case, QWEN_ATOMIC_VARIANT)
    with pytest.raises(InvalidInputError, match="syntax input"):
        prompt_for_case(
            _CODER, replace(case, context={"atomic_kind": "compare"}), QWEN_ATOMIC_VARIANT
        )
    with pytest.raises(InvalidInputError, match="bounded context"):
        prompt_for_case(_CODER, _case("x" * 3072), QWEN_ATOMIC_VARIANT)
    with pytest.raises(InvalidInputError, match="native Ollama"):
        BenchmarkTransport().request(
            hosted_shape, prompt_for_case(_CODER, case, QWEN_ATOMIC_VARIANT)
        )
    with pytest.raises(InvalidInputError, match="target model"):
        BenchmarkTransport().request(
            _target(_MICRO), prompt_for_case(_CODER, case, QWEN_ATOMIC_VARIANT)
        )


def test_tuned_report_retains_exact_settings_and_regrades_normally():
    case, target = _case(), _target()
    suite = RoleSuite("frozen", (case,))
    variants = ("generic", QWEN_ATOMIC_VARIANT)
    settings = {"repeat": 1, "shuffle_seed": 42, "evidence": _EVIDENCE}
    plan = freeze_atomic_experiment(suite, [target], variants=variants, **settings)
    legacy = freeze_atomic_experiment(suite, [target], variants=("generic",), **settings)
    assert legacy["transport_profiles"]["loopback_ollama_v1"] == transport_profile()
    tuned_profile = plan["transport_profiles"]["loopback_ollama_v1"]
    assert tuned_profile == transport_profile(qwen_atomic=True)
    assert tuned_profile["variant_override"]["variant"] == QWEN_ATOMIC_VARIANT
    assert plan["cells"][0] == legacy["cells"][0]
    assert plan["cells"][0]["prompt_sha256"] != plan["cells"][1]["prompt_sha256"]
    with pytest.raises(InvalidInputError, match="frozen experiment plan"):
        _experiment_admission(Namespace(command="run"), suite, [target], list(variants))
    document = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "model_targets_sha256": plan["targets_sha256"],
        "experiment_plan_sha256": plan["plan_sha256"],
        "transport_profiles": plan["transport_profiles"],
        "qualified": False,
        "auto_promoted": False,
        "results": [
            _observation(target, case, variant, output).to_dict()
            for variant, output in zip(variants, (_INVALID, _VALID), strict=True)
        ],
    }
    assert audit_atomic_experiment(
        plan,
        document,
        suite,
        [target],
        evidence=_EVIDENCE,
    )["complete_for_analysis"]
    document["transport_profiles"] = legacy["transport_profiles"]
    with pytest.raises(InvalidInputError, match="frozen Qwen transport profile"):
        audit_atomic_experiment(plan, document, suite, [target], evidence=_EVIDENCE)
