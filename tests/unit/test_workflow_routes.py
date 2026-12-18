"""Operator preconditions for a workflow rollout are explicit and canonical."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.controller.workflow_routes import WorkflowRoute
from potbot.domain.errors import InvalidInputError


def route():
    return WorkflowRoute(
        item_id=uuid4(),
        revision_id=uuid4(),
        target="installed",
        assessment_sha256="a" * 64,
        step_id="read",
        baseline_epoch=2,
        candidate_epoch=3,
        baseline_review_id=uuid4(),
        candidate_review_id=uuid4(),
        evaluator_revision="fixture/v1",
        max_promoted_allocations=2,
    )


def test_workflow_contract_has_stable_json_and_pins_both_reviews():
    spec = route()
    body = spec.contract()
    assert json.loads(json.dumps(body)) == body
    assert body["item_id"] == str(spec.item_id)
    assert body["revision_id"] == str(spec.revision_id)
    assert body["baseline_review_id"] != body["candidate_review_id"]
    assert replace(spec, candidate_epoch=4).contract() != body
    assert replace(spec, evaluator_revision="fixture/v2").contract() != body


@pytest.mark.parametrize(
    "change",
    [
        {"step_id": ""},
        {"step_id": "a\nb"},
        {"evaluator_revision": " "},
        {"evaluator_revision": "é" * 65},
        {"max_promoted_allocations": 0},
        {"max_promoted_allocations": 101},
        {"max_promoted_allocations": True},
        {"assessment_sha256": "1" * 63},
        {"target": "../installed"},
        {"baseline_epoch": 0},
        {"candidate_epoch": True},
        {"revision_id": "current"},
        {"baseline_review_id": None},
        {"candidate_review_id": "newest"},
    ],
)
def test_workflow_rollout_rejects_ambiguous_controls(change):
    with pytest.raises(InvalidInputError):
        replace(route(), **change).contract()
