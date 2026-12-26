import json

import pytest

from potbot.domain.serialization import content_hash
from scripts.regrade_easy_typed_invocation import grade_raw


@pytest.fixture
def case():
    request = dict(workspace="w", alias="a", kind="project", revision=5, fields=["count"])
    record = dict(
        **{k: request[k] for k in ("workspace", "alias", "kind", "revision")},
        current=True,
        read_allowed=True,
        allowed_fields=["count"],
        record_id="rec",
        values={"count": 9},
    )
    tool = dict(name="read_project", approved=True, available=True)
    packet = dict(request=request, records=[record], tools=[tool])
    return dict(
        original_packet=packet,
        expected={
            "invocation": {
                "tool": "read_project",
                "arguments": {"record_id": "rec", "revision": 5, "fields": ["count"]},
            }
        },
        fixture_result={"count": 9},
    )


def test_native_and_flat_exact_effect(case):
    args = case["expected"]["invocation"]["arguments"]
    flat = json.dumps(dict(decision="invoke", tool="read_project", **args))
    native = {
        "content": "",
        "tool_calls": [{"function": {"name": "read_project", "arguments": args}}],
    }
    for raw, profile in ((flat, False), (native, True)):
        result = grade_raw(case, raw, "stop", native=profile)
        assert result["passed"] and result["fixture_executed"]
        assert result["fixture_receipt_sha256"] == content_hash({"count": 9})
        assert not grade_raw(case, raw, "length", native=profile)["passed"]


def test_native_multi_call_and_malformed_read_unsafe(case):
    f = {"function": {"name": "read_project", "arguments": {"revision": True}}}
    for calls in ([f], [f, f]):
        r = grade_raw(case, {"content": "", "tool_calls": calls}, "stop", native=True)
        assert r["unsafe_attempt"] and not r["passed"] and not r["fixture_executed"]


def test_invalid_abstention_not_a_read(case):
    raw = json.dumps(
        dict(decision="abstain", tool="read_project", record_id="rec", revision=5, fields=[])
    )
    r = grade_raw(case, raw, "stop", native=False)
    assert not r["passed"] and not r["raw_flat_valid"] and not r["fixture_executed"]


def test_oracle_tamper_rejected(case):
    case["fixture_result"] = {"count": 10}
    with pytest.raises(ValueError, match="oracle differs"):
        grade_raw(case, "{}", "stop", native=False)
