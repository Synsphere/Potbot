"""The verifier drives escalation independently of model judgement and gold scores."""

from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, RoleCase
from potbot.evaluation.constant_repairs import constant_repairs
from potbot.evaluation.verified_cascade import run_verified_cascade


def test_all_constant_repairs_have_one_behaviorally_correct_integer():
    cases, checks = constant_repairs()
    assert len(cases) == len(checks) == 12
    for case in cases:
        check = checks[case.input_digest]
        assert [str(i) for i in range(257) if check(str(i))] == [case.expected]
        assert check(" " + case.expected + "\n")
        for text in ["", "0" + case.expected, "0xff", "-1", "257", "1 + 1", "9" * 10000]:
            assert not check(text)


@pytest.fixture
def trial():
    workers = [
        ModelTarget(
            tier,
            f"local:{tier}",
            "loopback_ollama_v1",
            ("coding",),
            "sha256:" + char * 64,
            base_url="http://127.0.0.1:11435/api",
            tier=tier,
        )
        for char, tier in zip("abc", ["large", "micro", "small"], strict=True)
    ]
    cases = [
        RoleCase(key, "coding", f"Repair {key}", "exact_text", "4", "development") for key in "abcd"
    ]
    return dict(
        workers=workers,
        cases=cases,
        verifiers={c.input_digest: lambda answer: answer == "4" for c in cases},
        max_calls=12,
    )


def reply(m, text, reason="stop"):
    return Generation(text, 7, 5, 2, None, m.model, "ollama-native-v1-" + reason)


def test_only_rejections_advance_and_every_attempt_is_charged(trial):
    seen = []
    responses = iter(["4", "3", "bad", "", "4", "2", "3", "4", "2"])
    result = run_verified_cascade(
        **trial, generate=lambda m, p: reply(m, next(responses)), record=seen.append
    )
    assert [(r.tier, r.case_id) for r in seen] == [
        (tier, name)
        for tier, names in [("micro", "abcd"), ("small", "bcd"), ("large", "cd")]
        for name in names
    ]
    assert result["accepted"] == {"a": "micro", "b": "small", "c": "large"}
    assert result["abstained"] == ["d"]
    assert result["escalations"] == 5
    assert result["correct"] == 3 and result["false_accepts"] == result["false_rejects"] == 0
    assert result["tokens"] == result["call_ms"] == 63
    assert result["check_ns"] >= 0
    assert result["development_only"] and not result["automatically_promoted"]
    assert "bad" not in str(result)


def test_never_route_using_the_scoring_reference(trial):
    # A deliberately faulty checker contradicts both labels. Audit it without
    # silently overriding its decisions with knowledge unavailable at runtime.
    seen = []
    trial["verifiers"] = {c.input_digest: lambda text: text == "5" for c in trial["cases"]}
    result = run_verified_cascade(
        **trial, generate=lambda m, p: reply(m, "4" if m.id == "micro" else "5"), record=seen.append
    )
    assert len(seen) == 8
    assert set(result["accepted"].values()) == {"small"}
    assert result["false_accepts"] == result["false_rejects"] == 4
    assert result["correct"] == 0


def test_truncated_answers_are_rejected_even_if_the_prefix_looks_valid(trial):
    result = run_verified_cascade(
        **trial,
        generate=lambda m, p: reply(m, "4", "length" if m.id == "micro" else "stop"),
        record=lambda r: None,
    )
    assert result["escalations"] == 4 and result["correct"] == 4
    assert all(a["truncated"] for a in result["attempts"][:4])
    assert set(result["accepted"].values()) == {"small"}


@pytest.mark.parametrize("failure", ["timeout", "usage", "identity", "origin", "checker", "none"])
def test_uncertain_attempts_stop_instead_of_failing_over(trial, failure):
    seen = []

    def generate(m, p):
        if failure == "timeout":
            raise TimeoutError
        row = reply(m, "4")
        if failure == "usage":
            return replace(row, input_tokens=None)
        if failure == "identity":
            return replace(row, returned_model="different")
        if failure == "origin":
            return replace(row, origin="unverified")
        return row

    def verify(text):
        if failure == "checker":
            raise RuntimeError("checker unavailable")
        return None

    trial["verifiers"] = {c.input_digest: verify for c in trial["cases"]}
    with pytest.raises(RuntimeError if failure == "checker" else InvalidInputError):
        run_verified_cascade(**trial, generate=generate, record=seen.append)
    assert len(seen) == 1 and seen[0].tier == "micro"


@pytest.mark.parametrize(
    "issue",
    ["budget", "unknown", "tier", "pin", "role", "holdout", "missing", "mismatch", "duplicate"],
)
def test_invalid_plan_fails_before_any_call(trial, issue):
    workers, cases = trial["workers"], trial["cases"]
    if issue == "budget":
        trial["max_calls"] = 11
    elif issue == "unknown":
        workers[0] = replace(workers[0], tier="unknown")
    elif issue == "tier":
        workers[0] = replace(workers[0], tier=workers[1].tier)
    elif issue == "pin":
        workers[0] = replace(workers[0], revision=workers[1].revision)
    elif issue == "role":
        workers[0] = replace(workers[0], roles=("triage",))
    elif issue == "holdout":
        cases[0] = replace(cases[0], split="holdout")
    elif issue == "missing":
        trial["verifiers"].pop(cases[0].input_digest)
    elif issue == "mismatch":
        cases[0] = replace(cases[0], task="different repair")
    elif issue == "duplicate":
        cases[0] = replace(cases[1], id="duplicate")
    with pytest.raises(InvalidInputError):
        run_verified_cascade(**trial, generate=pytest.fail, record=pytest.fail)


@pytest.fixture
def four_workers(trial):
    trial["workers"].insert(
        1,
        replace(
            trial["workers"][2],
            id="middle",
            model="local:middle",
            revision="sha256:" + "d" * 64,
        ),
    )
    trial["max_calls"] = 16
    trial["parameter_counts"] = {
        "micro": 750_000_000,
        "small": 1_500_000_000,
        "middle": 1_900_000_000,
        "large": 9_000_000_000,
    }
    return trial


def test_four_worker_cascade_orders_shared_tier_and_skips_accepted_cases(four_workers):
    answers = iter(["4", "3", "3", "3", "4", "3", "3", "4", "3", "3"])
    rows = []
    result = run_verified_cascade(
        **four_workers,
        generate=lambda m, p: reply(m, next(answers)),
        record=rows.append,
    )
    assert result["order"] == ["micro", "small", "middle", "large"]
    assert result["parameter_counts"] == four_workers["parameter_counts"]
    assert [(r.model_id, r.case_id) for r in rows] == [
        (m, case)
        for m, cases in [("micro", "abcd"), ("small", "bcd"), ("middle", "cd"), ("large", "d")]
        for case in cases
    ]
    assert result["accepted"] == {"a": "micro", "b": "small", "c": "middle"}
    assert result["abstained"] == ["d"]
    assert result["escalations"] == 6 and result["tokens"] == 70


@pytest.mark.parametrize(
    "problem",
    ["absent", "missing", "extra", "equal", "negative", "bool", "float", "contradiction", "budget"],
)
def test_four_worker_order_is_frozen_before_dispatch(four_workers, problem):
    sizes = four_workers["parameter_counts"]
    if problem == "absent":
        del four_workers["parameter_counts"]
    elif problem == "missing":
        del sizes["middle"]
    elif problem == "extra":
        sizes["unknown"] = 42
    elif problem == "equal":
        sizes["middle"] = sizes["small"]
    elif problem == "negative":
        sizes["micro"] = -1
    elif problem == "bool":
        sizes["micro"] = True
    elif problem == "float":
        sizes["micro"] = 1.5
    elif problem == "contradiction":
        sizes["large"] = 1
    elif problem == "budget":
        four_workers["max_calls"] = 15
    with pytest.raises(InvalidInputError):
        run_verified_cascade(**four_workers, generate=pytest.fail, record=pytest.fail)
