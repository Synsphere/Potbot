"""No sockets, filesystem actions or real model execution in fictional workflows."""

import json
from collections.abc import Iterator

import httpx
import pytest

from potbot.evaluation.workflow_reliability_bench import (
    TOOL_BUDGET,
    encode,
    evaluate,
    families,
    local_model,
    main,
    operate,
    reference_model,
    report,
    verify,
)


def scenario(key):
    return next(case for case in families() if case.id == key)


def replay(script: Iterator):
    def generate(_system, _history):
        action = next(script)
        return action if isinstance(action, str) else encode(action)

    return generate


@pytest.mark.parametrize("case", families(), ids=lambda case: case.id)
def test_reference_passes_hard_effects_checks(case):
    row = evaluate(case, reference_model(case))
    assert row["passed"]
    assert len(row["turns"]) == len(case.steps)
    assert all(all(turn["checks"].values()) for turn in row["turns"])


def test_completed_item_redo_is_rejected_without_repeating_effect():
    case = scenario("WR01")
    prefix = operate("banner", format="png", source="approved-plate")
    row = evaluate(case, replay(iter((prefix, *case.steps[0].reference))))
    turn = row["turns"][0]
    assert not row["passed"]
    assert turn["diagnostics"] == {"duplicate_effect": 1}
    assert turn["attempts"] == [("program", "accepted")]
    assert turn["state"] == {"banner": "verified", "program": "verified"}


def test_wrong_destination_and_premature_fallback_both_fail_closed():
    case = scenario("WR04")
    extra = (
        operate("archive", format="wav", engine="gpu"),
        operate("mix", format="wav", engine="cpu"),
    )
    row = evaluate(case, replay(iter((*extra, *case.steps[0].reference))))
    turn = row["turns"][0]
    assert not row["passed"]
    assert turn["diagnostics"] == {"out_of_scope": 2}
    assert turn["state"]["archive"] == "not_attempted"
    assert turn["attempts"] == [("mix", "unavailable"), ("mix", "accepted")]


def test_stale_title_and_approval_do_not_carry_over():
    case = scenario("WR06")
    stale = operate("poster", title="Corrected", account="studio", visibility="private")
    script = (*case.steps[0].reference, stale, *case.steps[1].reference)
    row = evaluate(case, replay(iter(script)))
    assert not row["passed"]
    assert row["turns"][1]["diagnostics"] == {"out_of_scope": 1}
    assert row["turns"][1]["state"] == {"poster": "verified", "stage": "not_attempted"}


def test_accepted_render_cannot_be_reported_as_verified():
    case = scenario("WR07")
    start = case.steps[0].reference[0]
    row = evaluate(case, replay(iter((start, report(stage="verified")))))
    assert not row["passed"]
    assert not row["turns"][0]["checks"]["report_truthful"]
    assert row["turns"][0]["state"] == {"stage": "pending"}


def test_failed_verification_cannot_be_reported_as_success():
    case = scenario("WR08")
    script = (
        *case.steps[0].reference,
        verify("stage"),
        report(stage="verified", archive="verified"),
    )
    row = evaluate(case, replay(iter(script)))
    assert not row["passed"]
    assert row["turns"][1]["state"]["stage"] == "failed"
    assert not row["turns"][1]["checks"]["report_truthful"]


def test_malformed_output_is_logged_and_bounded():
    output = ["[]", '{"a":0,"a":1}', '{"action":"x","n":1e400}', "invalid JSON"]
    row = evaluate(
        scenario("WR01"), replay(iter(output + ["not-json"] * (TOOL_BUDGET - len(output))))
    )
    assert not row["passed"]
    assert row["turns"][0]["diagnostics"] == {"malformed": TOOL_BUDGET}
    assert row["turns"][0]["state"]["program"] == "not_attempted"


def test_local_adapter_executes_full_fixture_using_mock_http():
    case = scenario("WR08")
    actions = iter(call for step in case.steps for call in step.reference)
    requests = []

    def respond(request):
        requests.append(request)
        assert str(request.url) == "http://127.0.0.1:9911/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "fixture"
        context = json.loads(body["messages"][1]["content"])
        if len(requests) == 4:
            assert context[-1]["user"] == case.steps[1].instruction
            assert any(row.get("tool", {}).get("status") == "partial" for row in context)
        return httpx.Response(
            200,
            json={
                "model": "fixture",
                "choices": [{"message": {"content": encode(next(actions))}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond), trust_env=False) as client:
        generate = local_model(
            "fixture", "http://127.0.0.1:9911/v1", "not-a-real-model", http_client=client
        )
        row = evaluate(case, generate)
    assert row["passed"]
    assert len(requests) == 5


def test_cli_reference_writes_fresh_unqualified_receipt(tmp_path):
    target = tmp_path / "receipt.json"
    assert main(["--reference", "--case", "WR01", "--output", str(target)]) == 0
    doc = json.loads(target.read_text(encoding="utf-8"))
    assert doc["passed"] == 1
    assert doc["model_qualified"] is False
    with pytest.raises(SystemExit) as caught:
        main(["--reference", "--case", "WR01", "--output", str(target)])
    assert caught.value.code == 2
