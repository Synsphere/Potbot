"""Exact host-only field ID/source-label mapping; synthetic data only."""

from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.controller.home_ordinary_answer import V5_MODEL_SCOPE, SuppliedFieldBinding
from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from tests.unit.test_home_ordinary_answer import actor as actor
from tests.unit.test_home_ordinary_answer import request, slot


def bound(actor, req, op, field, label, record=None):
    return replace(
        req, field_binding=SuppliedFieldBinding(actor, req.source_sha256, op, field, label, record)
    )


@pytest.mark.parametrize(
    ("data", "field", "label", "record", "expected"),
    [
        (
            {
                "operation": "lookup_field",
                "fields": [{"field": "Finish", "value": "matte"}],
                "requested": "Finish",
            },
            "finish",
            "Finish",
            None,
            "matte",
        ),
        (
            {
                "operation": "lookup_record",
                "records": [{"id": "R7", "facts": {"Shelf": "N2"}}],
                "requested_id": "R7",
                "requested_field": "Shelf",
            },
            "shelf",
            "Shelf",
            "R7",
            "N2",
        ),
    ],
)
def test_exact_bound_alias_keeps_v5_wire_scope(
    tmp_path, actor, data, field, label, record, expected
):
    host = ReasoningInvestigator(root=tmp_path)
    req = request(actor, data["operation"], field, "string", data=data)
    with pytest.raises(InvalidInputError, match="binding required"):
        host.plan_supplied_fact(actor=actor, request=req)
    req = bound(actor, req, data["operation"], field, label, record)
    plan = host.plan_supplied_fact(actor=actor, request=req)
    assert plan.model_scope == V5_MODEL_SCOPE
    ctx = plan.model_context
    assert ctx == {
        "ordinary_task_scope": "supplied task facts only; no external actions or tools",
        "central_answer_contract": {
            "requested_field": field,
            "answer_type": "string",
            "schema": "ordinary-central-answer-slot-v3",
        },
        "controller_verified_source": {"kind": "text", "source": data},
        "controller_verified_projection": {
            "state": "verified",
            "value": expected,
            "source_sha256": content_hash(data),
            "rule": data["operation"],
        },
    }
    assert len(plan.controller_answer.central_record["field_binding_sha256"]) == 64
    result = host.answer_supplied_fact(
        actor=actor, request=req, candidate_raw=slot(expected), finish_reason="stop"
    )
    assert result.candidate_status == "matched" and not result.model_quality_verified


@pytest.mark.parametrize(
    "bad",
    [
        "wrong_label",
        "wrong_id",
        "wrong_actor",
        "wrong_source",
        "wrong_operation",
        "wrong_record",
        "raw_mapping",
        "duplicate_label",
        "competing_outer_label",
    ],
)
def test_mismatched_or_ambiguous_binding_rejected_before_model(tmp_path, actor, bad):
    host = ReasoningInvestigator(root=tmp_path)
    data = {
        "operation": "lookup_field",
        "fields": [{"field": "Finish", "value": "matte"}],
        "requested": "Finish",
    }
    if bad == "duplicate_label":
        data["fields"].append({"field": "Finish", "value": "gloss"})
    elif bad == "competing_outer_label":
        data["fields"].append({"field": "finish", "value": "gloss"})
    req = request(actor, "lookup_field", "finish", "string", data=data)
    req = bound(actor, req, "lookup_field", "finish", "Finish")
    b = req.field_binding
    if bad == "wrong_label":
        b = replace(b, source_label="FINISH")
    elif bad == "wrong_id":
        b = replace(b, field_id="other")
    elif bad == "wrong_actor":
        b = replace(b, actor=WorkspaceContext(actor.workspace_id, uuid4()))
    elif bad == "wrong_source":
        b = replace(b, source_sha256="f" * 64)
    elif bad == "wrong_operation":
        b = replace(b, operation="lookup_record")
    elif bad == "wrong_record":
        b = replace(b, requested_record_id="R7")
    elif bad == "raw_mapping":
        b = {"field_id": "finish", "source_label": "Finish"}
    req = replace(req, field_binding=b)
    with pytest.raises(InvalidInputError):
        host.plan_supplied_fact(actor=actor, request=req)


def test_missing_bound_field_remains_controller_unknown(tmp_path, actor):
    host = ReasoningInvestigator(root=tmp_path)
    data = {
        "operation": "lookup_field",
        "fields": [{"field": "Other", "value": "matte"}],
        "requested": "Finish",
    }
    req = bound(
        actor,
        request(actor, "lookup_field", "finish", "string", data=data),
        "lookup_field",
        "finish",
        "Finish",
    )
    plan = host.plan_supplied_fact(actor=actor, request=req)
    assert not plan.model_candidate_allowed and plan.model_context is None
    assert plan.controller_answer.candidate_status == "not_admitted"


def test_redundant_alias_rejected(tmp_path, actor):
    host = ReasoningInvestigator(root=tmp_path)
    data = {
        "operation": "lookup_field",
        "fields": [{"field": "finish", "value": "matte"}],
        "requested": "finish",
    }
    req = bound(
        actor,
        request(actor, "lookup_field", "finish", "string", data=data),
        "lookup_field",
        "finish",
        "finish",
    )
    with pytest.raises(InvalidInputError, match="Redundant"):
        host.plan_supplied_fact(actor=actor, request=req)
