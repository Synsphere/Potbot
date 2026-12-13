"""End-to-end local selector trials with deterministic transport fixtures."""

from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoutingTargets,
    observe_case,
)
from potbot.evaluation.selector_trial import run_selector_trial


def model(name, tier="micro"):
    return ModelTarget(
        name,
        name,
        "loopback_openai",
        ("triage", "coding"),
        "v1",
        base_url="http://127.0.0.1:11434/v1",
        tier=tier,
    )


def cohort(prefix, size):
    cases = [
        RoleCase(
            f"{prefix}{i}",
            "coding",
            f"Example {prefix} {i}",
            "exact_text",
            "private-gold",
            context={"difficulty": "complex"},
        )
        for i in range(size)
    ]
    rows = [
        observe_case(
            model=m,
            case=c,
            variant="generic",
            trial=1,
            retain_response=True,
            generate=lambda t, p: Generation("private-gold", 10, 4, 2, 0, t.model),
        )
        for c in cases
        for m in (model("tiny"), model("big", "large"))
    ]
    return cases, rows


@pytest.fixture
def trial():
    calibration_cases, calibration = cohort("past", 35)
    challenges, workers = cohort("fresh", 35)
    return dict(
        calibration_cases=calibration_cases,
        calibration=calibration,
        challenges=challenges,
        workers=workers,
        selectors=[model("first"), model("second")],
        max_calls=70,
    )


def test_blind_trial_and_fixed_costs(trial):
    seen = []
    receipts = []

    def generate(t, p):
        seen.append((t.id, p.user))
        return Generation(
            '{"model_id":"tiny"}' if t.id == "first" else "invalid", 5, 2, 1, 0, t.model
        )

    result = run_selector_trial(**trial, generate=generate, record=receipts.append)
    assert len(receipts) == 70 and [name for name, _ in seen[:4]] == [
        "first",
        "second",
        "second",
        "first",
    ]
    assert all("private-gold" not in p and "Example fresh" in p for _, p in seen)
    assert receipts[0].input_sha256 == trial["workers"][0].input_sha256
    assert receipts[0].prompt_sha256 != trial["workers"][0].prompt_sha256
    assert result["recommendation"]["model_id"] == "first"
    assert result["fixed_costs"]["tiny"] == dict(tokens=210, elapsed_ms=350, billed_microunits=0)
    assert result["selectors"][0]["tokens"] == 315
    assert result["selectors"][1]["invalid"] == 35
    assert result["selectors"][1]["tokens"] == 105
    assert result["fixed_correct"] == {"tiny": 35, "big": 35}
    assert not result["automatically_promoted"]


@pytest.mark.parametrize(
    "issue",
    [
        "budget",
        "difficulty",
        "revision",
        "answer",
        "score",
        "missing",
        "duplicate",
        "prompt",
        "role",
        "overlap",
    ],
)
def test_reject_before_inference(trial, issue):
    rows = trial["workers"]
    if issue == "budget":
        trial["max_calls"] = 69
    elif issue == "difficulty":
        trial["challenges"][2].context["difficulty"] = "simple"
    elif issue == "revision":
        trial["workers"] = [replace(r, revision="v2") for r in rows]
    elif issue == "answer":
        rows[0] = replace(rows[0], response="changed")
    elif issue == "score":
        rows[0] = replace(rows[0], score=0)
    elif issue == "missing":
        rows.pop()
    elif issue == "duplicate":
        rows.append(rows[0])
    elif issue == "prompt":
        rows[0] = replace(rows[0], prompt_sha256="a" * 64)
    elif issue == "role":
        trial["selectors"] = [replace(model("first"), roles=("coding",))]
    elif issue == "overlap":
        trial["challenges"], trial["workers"] = cohort("past", 35)
    with pytest.raises(InvalidInputError):
        run_selector_trial(**trial, generate=pytest.fail, record=pytest.fail)


def test_stricter_targets_withhold_without_calls(trial):
    result = run_selector_trial(
        **trial, targets=RoutingTargets(complex=91), generate=pytest.fail, record=pytest.fail
    )
    assert result["decision"] == "insufficient_choices"


@pytest.mark.parametrize("failure", ["mismatch", "transport", "usage"])
def test_partial_receipt_stops_dispatch(trial, failure):
    receipts = []

    def generate(t, p):
        if failure == "transport":
            raise TimeoutError
        return Generation(
            "{}",
            5,
            2,
            None if failure == "usage" else 1,
            0,
            "other" if failure == "mismatch" else t.model,
        )

    result = run_selector_trial(**trial, generate=generate, record=receipts.append)
    assert result["decision"] == "incomplete"
    assert result["attempts"] == len(receipts) == 1
    assert "recommendation" not in result


def test_schema_variant_requires_ollama_and_preserves_invalid_attempts(trial):
    with pytest.raises(InvalidInputError):
        run_selector_trial(
            **trial, selector_variant="selector_json_v1", generate=pytest.fail, record=pytest.fail
        )
    trial["selectors"] = [
        replace(
            model("local"),
            backend="loopback_ollama_v1",
            base_url="http://127.0.0.1:11435/api",
            revision="sha256:" + "b" * 64,
        )
    ]
    trial["max_calls"] = 35
    receipts = []

    def generate(t, p):
        assert p.worker_ids == ("tiny", "big")
        assert "private-gold" not in p.user
        return Generation('{"model_id":"unknown"}', 5, 2, 1, 0, t.model)

    report = run_selector_trial(
        **trial,
        selector_variant="selector_json_v1",
        generate=generate,
        record=receipts.append,
    )
    assert len(receipts) == 35
    assert all(r.variant == "selector_json_v1" and r.score == 0 for r in receipts)
    assert report["selectors"][0]["invalid"] == 35
    assert report["selectors"][0]["tokens"] == 105
    assert not report["automatically_promoted"]
