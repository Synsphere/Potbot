import json
from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.model_adapter_benchmark import (
    AdapterPlan,
    contract_for_probe,
    document_extraction_case,
    run_adapter,
)
from potbot.models.model_io_adapters import (
    AnswerContract,
    adapt_input,
    adapt_output,
    native_inputs,
    unique_score_winner,
)


def test_normalization_is_only_unambiguous_representation():
    p = "qwen2-coder-native-v1"
    integer = AnswerContract("integer")
    for raw in ["7.0", '{"answer":7}', "\x60\x60\x60text\n7\n\x60\x60\x60"]:
        assert adapt_output(p, raw, integer, finish_reason="stop") == "7"
    for raw in [
        "Answer maybe 7 or 8",
        '{"answer":7,"answer":8}',
        '{"answer":true}',
        '{"answer":NaN}',
        "7.2",
    ]:
        assert adapt_output(p, raw, integer, finish_reason="stop") is None
    assert adapt_output(p, "7", integer, finish_reason="length") is None
    schema = AnswerContract("object", (("answer", "integer"),))
    assert adapt_output(p, '{"answer":7.0}', schema, finish_reason="stop") == '{"answer":7}'
    assert adapt_output(p, '{"answer":7,"extra":2}', schema, finish_reason="stop") is None


def test_lfm_schema_has_no_reference_values_and_native_scoring_is_not_synthesis():
    c = document_extraction_case("complex", 27)
    packet = adapt_input(
        "lfm-extract-schema-v1",
        "LFM2-1.2B-Extract",
        "Follow instructions",
        c.prompt,
        contract_for_probe(c),
    )
    assert "additionalProperties" in packet.system
    assert c.structured["record"] not in packet.system
    assert str(c.structured["quantity"]) not in packet.system
    assert native_inputs("minicheck-factual-v1", task="source", items=("claim",)) == (
        ("source", "claim"),
    )
    assert (
        native_inputs("skywork-reward-v1", task="request", items=("response",))[0][0]["role"]
        == "user"
    )
    assert unique_score_winner([0.3, 0.7]) == 1
    assert unique_score_winner([0.5, 0.5]) is None
    with pytest.raises(InvalidInputError):
        adapt_input("lfm25-schema-v1", "Qwen2.5-Coder", "s", "task", AnswerContract("integer"))


def test_adapter_benchmark_preserves_strict_and_adapted_scores_with_resume(tmp_path):
    target = ModelTarget(
        "q",
        "Qwen2.5-Coder-0.5B-Instruct",
        "loopback_openai",
        ("coding",),
        "rev",
        base_url="http://127.0.0.1:8000/v1",
        max_output_tokens=64,
    )
    p = AdapterPlan(target, "coding", "standard", "qwen2-coder-native-v1")
    cases = dict(p.cases)
    lookup = {}
    for case in cases.values():
        req = adapt_input(
            p.profile,
            target.model,
            "Solve the synthetic test. Follow its exact answer format. Do not execute tools or commands.",
            case.prompt,
            contract_for_probe(case),
        )
        lookup[req.user] = case
    calls = []

    def generate(t, packet):
        case = lookup[packet.user]
        calls.append(packet.identity)
        text = json.dumps(case.structured) if case.structured else str(case.expected) + ".0"
        return Generation(text, 3, 10, 2, 0, t.model, finish_reason="stop")

    r = run_adapter(p, tmp_path, generate, max_new_cases=2)
    assert r["adapted_passed"] == 2 and r["strict_passed"] == 0
    r = run_adapter(p, tmp_path, generate)
    assert r["adapted_passed"] == 12 and r["strict_passed"] < 12
    assert len(set(calls)) == 12 and not r["meets_adapter_probe_target"]
    with pytest.raises(StateMismatchError):
        run_adapter(replace(p, profile="raw-v1"), tmp_path, generate)


def test_live_graph_adapter_preserves_contract_and_rejects_repair():
    from potbot.models.model_io_adapters import (
        adapt_graph_input,
        adapt_graph_output,
        graph_profile_supported,
    )

    system, user = adapt_graph_input(
        "lfm25-schema-v1",
        "LFM2.5-350M",
        "Original scope",
        "Task and prior data",
        "hypothesis_generator",
        {},
    )
    assert "Original scope" in system and '"hypotheses"' in system and "Task and prior data" in user
    raw = '\x60\x60\x60json\n{"hypotheses":[{"hypothesis":"h","assumptions":[],"questions":[]}]}\n\x60\x60\x60'
    canonical = adapt_graph_output(
        "lfm25-schema-v1", "hypothesis_generator", raw, finish_reason="stop"
    )
    assert json.loads(canonical)["hypotheses"][0]["hypothesis"] == "h"
    assert (
        adapt_graph_output(
            "lfm25-schema-v1", "hypothesis_generator", "This is JSON: " + raw, finish_reason="stop"
        )
        is None
    )
    assert (
        adapt_graph_output("lfm25-schema-v1", "hypothesis_generator", raw, finish_reason="length")
        is None
    )
    assert not graph_profile_supported("lfm-extract-schema-v1", "synthesizer")


def test_gemini_native_chat_exact_profile_and_fenced_json():
    from potbot.models.model_io_adapters import compatible

    profile = "gemini-native-chat-v1"
    model = "gemini-3.6-flash"
    contract = AnswerContract("object", (("choice", "string"),))
    assert compatible(profile, model)
    for other in ("gemini-flash-latest", "gemini-3.8-flash", "gemini-3.6-flash-preview"):
        assert not compatible(profile, other)
        with pytest.raises(InvalidInputError):
            adapt_input(profile, other, "system", "task", contract)

    task = "Select the meaning-preserving option from a source and four candidates."
    adapted = adapt_input(profile, model, "original system", task, contract)
    assert adapted.system == "original system"
    assert adapted.user.startswith(task + "\n")
    assert '"choice":{"type":"string"}' in adapted.user
    assert "additionalProperties" in adapted.user and not adapted.native_json

    fence = '\x60\x60\x60json\n{"choice":"C"}\n\x60\x60\x60'
    assert adapt_output(profile, fence, contract, finish_reason="stop") == '{"choice":"C"}'
    assert adapt_output("raw-v1", fence, contract, finish_reason="stop") == fence
    assert adapt_output(profile, fence, contract, finish_reason="length") is None
    for invalid in (
        "Explanation: " + fence,
        fence + "\nAdditional commentary",
        fence + "\n" + fence,
        '{"choice":"A","choice":"C"}',
        '{"choice":"A","note":"extra"}',
        '{"choice":3}',
        '{"wrong_field":"C"}',
    ):
        assert adapt_output(profile, invalid, contract, finish_reason="stop") is None
