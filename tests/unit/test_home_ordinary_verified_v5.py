"""Actual Home controller matches V5 verified-only typed source rules."""

import hashlib
from unittest.mock import Mock

import pytest

from potbot.controller.home_ordinary_answer import (
    EXTENDED_MODEL_SCOPE,
    V5_MODEL_SCOPE,
    VERIFIED_ONLY_ADDENDUM,
    VERIFIED_ONLY_SUFFIX,
)
from potbot.controller.ordinary_verified_projection_v5 import project_source
from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.domain.errors import InvalidInputError
from tests.unit.test_home_ordinary_answer import actor as actor
from tests.unit.test_home_ordinary_answer import request, slot


@pytest.mark.parametrize(
    "data,field,kind,source_kind,expected",
    [
        (
            {"operation": "multiply_add", "operands": [4, 5, 3]},
            "result",
            "integer",
            "arithmetic",
            23,
        ),
        (
            {"operation": "multiply_subtract", "operands": [5, 6, 2]},
            "result",
            "integer",
            "arithmetic",
            28,
        ),
        ({"operation": "exact_divide", "operands": [24, 6]}, "result", "integer", "arithmetic", 4),
        (
            {"operation": "exact_percent", "operands": [25, 20]},
            "result",
            "integer",
            "arithmetic",
            5,
        ),
        (
            {
                "operation": "lookup_field",
                "fields": [{"field": "color", "value": "blue"}],
                "requested": "color",
            },
            "color",
            "string",
            "text",
            "blue",
        ),
        (
            {
                "operation": "replace_token",
                "text": "Red green blue",
                "index": 1,
                "replacement": "amber",
            },
            "text",
            "string",
            "text",
            "Red amber blue",
        ),
        (
            {"operation": "replace_digits", "code": "ABC-123", "digits": "456"},
            "code",
            "string",
            "text",
            "ABC-456",
        ),
        (
            {
                "operation": "lookup_record",
                "records": [{"id": "A", "facts": {"color": "green"}}],
                "requested_id": "A",
                "requested_field": "color",
            },
            "color",
            "string",
            "text",
            "green",
        ),
    ],
)
def test_v5_model_payload_exact_computed_projection(
    tmp_path, actor, data, field, kind, source_kind, expected
):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, data["operation"], field, kind, data=data)
    plan = host.plan_supplied_fact(actor=actor, request=req)
    assert plan.model_scope == V5_MODEL_SCOPE
    assert plan.model_candidate_allowed and plan.model_system_suffix == VERIFIED_ONLY_SUFFIX
    context = plan.model_context
    assert context["controller_verified_source"] == {"kind": source_kind, "source": data}
    assert context["controller_verified_projection"] == project_source(source_kind, data)
    assert context["controller_verified_projection"]["value"] == expected
    assert context["central_answer_contract"] == {
        "requested_field": field,
        "answer_type": kind,
        "schema": "ordinary-central-answer-slot-v3",
    }
    assert plan.controller_answer.central_record["slot"]["answer"] == expected
    result = host.answer_supplied_fact(
        actor=actor, request=req, candidate_raw=slot(expected), finish_reason="stop"
    )
    assert result.candidate_status == "matched" and not result.model_quality_verified


@pytest.mark.parametrize(
    "data,field,kind",
    [
        ({"operation": "exact_divide", "operands": [24, 0]}, "result", "integer"),
        ({"operation": "exact_divide", "operands": [25, 6]}, "result", "integer"),
        ({"operation": "exact_percent", "operands": [25, 1]}, "result", "integer"),
        ({"operation": "lookup_field", "fields": [], "requested": "color"}, "color", "string"),
        (
            {
                "operation": "lookup_field",
                "fields": [{"field": "color", "value": "blue"}, {"field": "color", "value": "red"}],
                "requested": "color",
            },
            "color",
            "string",
        ),
        (
            {
                "operation": "replace_token",
                "text": "Red green blue",
                "index": 5,
                "replacement": "amber",
            },
            "text",
            "string",
        ),
        (
            {
                "operation": "lookup_record",
                "records": [{"id": "A", "facts": {"color": "green"}}],
                "requested_id": "B",
                "requested_field": "color",
            },
            "color",
            "string",
        ),
    ],
)
def test_v5_unknown_controller_no_model_context(tmp_path, actor, data, field, kind):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, data["operation"], field, kind, data=data)
    fake_model = Mock()
    plan = host.plan_supplied_fact(actor=actor, request=req)
    if plan.model_candidate_allowed:
        fake_model(plan.model_context, plan.model_system_suffix)
    fake_model.assert_not_called()
    assert (
        plan.model_scope is None and plan.model_context is None and plan.model_system_suffix is None
    )
    assert plan.controller_answer.candidate_status == "not_admitted"
    assert plan.controller_answer.central_record["slot"]["answer"] is None
    assert "could not be determined" in plan.controller_answer.text


@pytest.mark.parametrize(
    "data,field,kind",
    [
        ({"operation": "multiply_add", "operands": [True, 5, 3]}, "result", "integer"),
        (
            {"operation": "multiply_add", "operands": [4, 5, 3], "projection": {"value": 999}},
            "result",
            "integer",
        ),
        ({"operation": "replace_digits", "code": "ABC-123", "digits": "abc"}, "code", "string"),
        (
            {
                "operation": "lookup_field",
                "fields": [{"field": "color", "value": "blue"}],
                "requested": "color",
            },
            "different",
            "string",
        ),
    ],
)
def test_v5_invalid_source_no_dispatch(tmp_path, actor, data, field, kind):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, data["operation"], field, kind, data=data)
    fake_model = Mock()
    with pytest.raises(InvalidInputError):
        plan = host.plan_supplied_fact(actor=actor, request=req)
        if plan.model_candidate_allowed:
            fake_model(plan.model_context, plan.model_system_suffix)
    fake_model.assert_not_called()


def test_old_operations_do_not_borrow_v5_scope(tmp_path, actor):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, "integer_sum", "total", "integer", operands=[8, 6])
    planned = host.plan_supplied_fact(actor=actor, request=req)
    assert planned.model_scope == EXTENDED_MODEL_SCOPE and planned.model_candidate_allowed
    assert planned.controller_answer.text == "The total is 14."
    assert (
        hashlib.sha256(VERIFIED_ONLY_ADDENDUM.encode()).hexdigest()
        == "442ff7d553f0c12d66da0b77305b6cd397e43207ad6a07efeba957bc35af584e"
    )
    assert (
        hashlib.sha256(VERIFIED_ONLY_SUFFIX.encode()).hexdigest()
        == "1b4085bf0aebf48538a3a5d1e50ed80c22fb8ce463bde274b2bcccba55b13ae2"
    )
