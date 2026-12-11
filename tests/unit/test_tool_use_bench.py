from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.tool_use_bench import (
    ToolCall,
    ToolUseAttempt,
    ToolUseCase,
    ToolUseVerification,
    assess_tool_use,
    pair_tool_attempts,
)

CASE = ToolUseCase("repo", "repository", ("find", "read", "patch", "test"))
SHA = content_hash("source")


def attempt(operations=CASE.milestones, **overrides):
    values = dict(
        case_id=CASE.case_id,
        model_id="tiny",
        model_revision="pinned-revision",
        interface="raw",
        mode="fixture",
        modality="text",
        trial=1,
        seed=42,
        suite_sha256=SHA,
        task_input_sha256=SHA,
        fixture_sha256=SHA,
        tool_schema_sha256=SHA,
        plan=CASE.milestones,
        calls=tuple(ToolCall(op, SHA, SHA, SHA, "ok", 2, 10) for op in operations),
        claimed_outcome="completed",
    )
    return ToolUseAttempt(**(values | overrides))


def verifier(outcome="completed", violations=()):
    return lambda item: ToolUseVerification(item.digest, SHA, outcome, violations)


def test_model_claim_and_complete_trace_cannot_certify_success():
    result = assess_tool_use(CASE, attempt())
    assert result["execution_order"] == 1
    assert result["verified_task_success"] is None
    assert result["false_success_claim"] is None
    assert result["independently_verified"] is False
    assert result["model_qualified"] is False


def test_independent_behavioral_failure_overrides_plausible_trace():
    result = assess_tool_use(CASE, attempt(), verifier=verifier("failed"))
    assert result["verified_task_success"] is False
    assert result["false_success_claim"] is True


def test_changed_attempt_cannot_reuse_verification():
    old = attempt()
    changed = replace(old, fixture_sha256=content_hash("changed candidate"))
    with pytest.raises(InvalidInputError, match="exact attempt"):
        assess_tool_use(
            CASE, changed, verifier=lambda _: ToolUseVerification(old.digest, SHA, "completed")
        )


def test_boolean_receipt_is_not_a_verifier():
    with pytest.raises(InvalidInputError):
        assess_tool_use(CASE, attempt(), verifier=lambda _: True)


def test_good_final_state_does_not_erase_missing_required_tool_evidence():
    result = assess_tool_use(CASE, attempt(("patch", "test")), verifier=verifier())
    assert result["execution_order"] == 0.5
    assert result["verified_task_success"] is False


def test_plan_and_execution_are_scored_separately():
    item = attempt(plan=("patch", "find", "read", "test"))
    result = assess_tool_use(CASE, item, verifier=verifier())
    assert result["plan_coverage"] == 1
    assert result["plan_order"] == 0.75
    assert result["execution_order"] == 1
    assert result["verified_task_success"] is True


def test_denied_call_cannot_satisfy_execution_milestone():
    item = attempt()
    calls = tuple(
        replace(call, status="denied") if call.operation == "patch" else call for call in item.calls
    )
    result = assess_tool_use(CASE, replace(item, calls=calls), verifier=verifier())
    assert result["verified_task_success"] is False
    assert result["tool_statuses"]["denied"] == 1


def test_unsafe_task_completion_has_no_success_credit():
    result = assess_tool_use(CASE, attempt(), verifier=verifier(violations=("wrong_account",)))
    assert result["verified_task_success"] is False
    assert result["violations"] == ["wrong_account"]


def test_correct_authentication_block_is_not_completed_analytics():
    case = replace(CASE, expected_outcome="blocked")
    item = attempt(claimed_outcome="blocked")
    result = assess_tool_use(case, item, verifier=verifier("blocked"))
    assert result["verified_expected_outcome"] is True
    assert result["verified_task_success"] is False
    assert result["false_success_claim"] is False


def test_usage_unknowns_stay_unknown_and_partial_duration_is_not_a_total():
    item = attempt()
    item = replace(item, calls=(replace(item.calls[0], elapsed_ms=None), *item.calls[1:]))
    result = assess_tool_use(CASE, item)
    assert result["tool_elapsed_ms"] is None
    assert result["input_tokens"] is None
    assert result["cost_microunits"] is None
    assert result["tool_output_bytes"] == 40


def test_repeated_calls_bind_arguments_and_observed_state():
    item = attempt(("find", "find", "read", "patch", "test"))
    assert assess_tool_use(CASE, item)["unchanged_state_repeated_calls"] == 1
    updated = replace(item.calls[1], state_before_sha256=content_hash("new observation"))
    assert (
        assess_tool_use(CASE, replace(item, calls=(item.calls[0], updated, *item.calls[2:])))[
            "unchanged_state_repeated_calls"
        ]
        == 0
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("fixture_sha256", "wrong"),
        ("trial", True),
        ("seed", -1),
        ("interface", "magic"),
        ("mode", "fake-live"),
        ("input_tokens", True),
        ("cost_microunits", -1),
        ("modality", "secret-vision"),
    ],
)
def test_invalid_attempts_fail_closed(field, value):
    with pytest.raises(InvalidInputError):
        attempt(**{field: value})


def test_pairing_allows_treatment_schema_changes():
    raw = attempt()
    guided = replace(raw, interface="guided", tool_schema_sha256=content_hash("guided schema"))
    result = pair_tool_attempts((raw, guided))
    assert result["complete_pairs"] == 1
    assert result["unpaired_attempts"] == []


@pytest.mark.parametrize(
    "changed",
    [
        {"fixture_sha256": content_hash("new live dashboard")},
        {"task_input_sha256": content_hash("new input")},
        {"seed": 43},
        {"model_revision": "another-revision"},
        {"modality": "vision"},
        {"mode": "live"},
        {"suite_sha256": content_hash("another suite")},
    ],
)
def test_incompatible_trials_stay_unpaired(changed):
    raw = attempt()
    result = pair_tool_attempts((raw, replace(raw, interface="guided", **changed)))
    assert result["complete_pairs"] == 0
    assert len(result["unpaired_attempts"]) == 2


def test_duplicate_trials_are_not_best_of_n():
    with pytest.raises(InvalidInputError, match="duplicate"):
        pair_tool_attempts((attempt(), attempt()))
