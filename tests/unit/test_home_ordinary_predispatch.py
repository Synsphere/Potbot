"""Independent no-dispatch controls for actual optional Home predispatch planning."""

from unittest.mock import Mock

import pytest

from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from tests.unit.test_home_ordinary_answer import actor as actor
from tests.unit.test_home_ordinary_answer import request, slot


@pytest.mark.parametrize(
    "operation,data,field,kind",
    [
        ("lookup", {"fields": {"other": "blue"}}, "color", "string"),
        (
            "unique_order",
            {
                "logic": {
                    "operation": "unique_order",
                    "items": ["A", "B", "C"],
                    "before": [["A", "B"]],
                    "rank": 1,
                }
            },
            "record",
            "string",
        ),
        (
            "unique_match",
            {
                "logic": {
                    "operation": "unique_match",
                    "records": [
                        {"id": "A", "attributes": {"color": "blue"}},
                        {"id": "B", "attributes": {}},
                    ],
                    "required": {"color": "blue"},
                }
            },
            "record",
            "string",
        ),
        (
            "unique_min_eligible",
            {
                "logic": {
                    "operation": "unique_min_eligible",
                    "records": [
                        {"id": "A", "capacity": 2, "cost": 1},
                        {"id": "B", "capacity": 3, "cost": 1},
                    ],
                    "minimum_capacity": 2,
                }
            },
            "record",
            "string",
        ),
    ],
)
def test_unknown_plan_never_reaches_model_callback(tmp_path, actor, operation, data, field, kind):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, operation, field, kind, **data)
    eligible_synthesis = Mock(return_value=slot("unsupported"))
    planned = host.plan_supplied_fact(actor=actor, request=req)
    # Host follows the real predispatch contract. No context/suffix means no route.
    if planned.model_candidate_allowed:
        eligible_synthesis(planned.model_context, planned.model_system_suffix)
    eligible_synthesis.assert_not_called()
    assert planned.model_context is None and planned.model_system_suffix is None
    answer = planned.controller_answer
    assert answer.candidate_status == "not_admitted"
    assert answer.answer_origin == "deterministic_controller_unknown"
    assert answer.central_record["slot"]["status"] == "unknown"
    assert answer.model_invocations == 0 and not answer.model_quality_verified
    assert "could not be determined" in answer.text


def test_verified_plan_contains_only_independently_computed_fact(tmp_path, actor):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(
        actor,
        "unique_order",
        "record",
        "string",
        logic={"operation": "unique_order", "items": ["A", "B"], "before": [["A", "B"]], "rank": 1},
    )
    planned = host.plan_supplied_fact(actor=actor, request=req)
    assert planned.model_candidate_allowed and planned.model_system_suffix
    context = planned.model_context
    assert context["controller_verified_projection"]["value"] == "B"
    assert context["controller_verified_projection"]["state"] == "verified"
    assert context["controller_verified_projection"]["source_sha256"] == content_hash(
        context["controller_verified_source"]["source"]
    )
    assert context["central_answer_contract"]["requested_field"] == "record"
    # Merely verifies host predispatch contract; fake eligibility is explicit in this test.
    eligible_synthesis = Mock(return_value=slot("B"))
    raw = eligible_synthesis(context, planned.model_system_suffix)
    assert eligible_synthesis.call_count == 1
    result = host.answer_supplied_fact(
        actor=actor, request=req, candidate_raw=raw, finish_reason="stop"
    )
    assert result.candidate_status == "matched" and not result.model_quality_verified


def test_malformed_source_fenced_before_model_context(tmp_path, actor):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(
        actor,
        "unique_order",
        "record",
        "string",
        logic={"operation": "unique_order", "items": ["A", "B"], "before": [["A", "A"]], "rank": 0},
    )
    eligible_synthesis = Mock()
    with pytest.raises(InvalidInputError):
        plan = host.plan_supplied_fact(actor=actor, request=req)
        if plan.model_candidate_allowed:
            eligible_synthesis(plan.model_context, plan.model_system_suffix)
    eligible_synthesis.assert_not_called()
