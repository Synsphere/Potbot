"""Exercise real runner and journal with a controlled inference callback (no network)."""

import json
from itertools import permutations

from potbot.evaluation.advanced_semantic_probes import NARRATIVE, narrative_cases
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.paraphrase_benchmark import run_screen
from potbot.evaluation.paraphrase_probes import cases


def target():
    return ModelTarget(
        "semantic-test",
        "test-model",
        "loopback_openai",
        ("synthesis",),
        "test-pin",
        base_url="http://127.0.0.1:8771/v1",
    )


def gen(model, answer):
    return Generation(
        json.dumps(answer), 10, 5, 5, returned_model=model.model, finish_reason="stop"
    )


def test_narrative_journal_resumes_without_repeating_completed_cases(tmp_path):
    probes = narrative_cases("simple", "screen")
    calls = []

    def generate(model, packet):
        case = next(c for c in probes if c.source in packet.user)
        calls.append(case.case_id)
        order = next(p for p in permutations(case.labels) if case.valid_order(p))
        return gen(model, {"order": " ".join(order)})

    opts = dict(suite=NARRATIVE)
    a = run_screen(
        target(), "simple", "screen", "raw-v1", tmp_path, generate, max_new_cases=1, **opts
    )
    assert a["scored"] == 1
    b = run_screen(target(), "simple", "screen", "raw-v1", tmp_path, generate, **opts)
    assert b["scored"] == 3 and len(set(calls)) == len(calls) == 3
    assert b["modes"]["ordering"]["outcomes"]["correct"] == 3
    assert not b["qualified"]
    assert (
        run_screen(target(), "simple", "screen", "raw-v1", tmp_path, generate, **opts)["scored"]
        == 3
    )
    assert len(calls) == 3


def test_original_generation_manifest_can_resume(tmp_path):
    probes = cases("simple", "screen")
    calls = []

    def generate(model, packet):
        case = next(c for c in probes if c.prompt in packet.user)
        calls.append(case.case_id)
        answer = (
            {"paraphrase": case.positives[0]}
            if case.mode == "generation"
            else {"choice": case.choice}
        )
        return gen(model, answer)

    assert (
        run_screen(target(), "simple", "screen", "raw-v1", tmp_path, generate, max_new_cases=1)[
            "scored"
        ]
        == 1
    )
    assert run_screen(target(), "simple", "screen", "raw-v1", tmp_path, generate)["scored"] == 12
    assert len(set(calls)) == len(calls) == 12
