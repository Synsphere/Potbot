"""Guard the paired development metrics against apparent but unsupported wins."""

from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.workflow_learning import ARMS, WorkflowObservation, compare_workflows


def _cases():
    return {
        arm: [
            WorkflowObservation(
                episode=uuid4(),
                workload=task,
                scope="one revision",
                decision=uuid4(),
                previous_failure=None,
                completed_stages=3,
                verdict=True,
                reported_tokens=(9, 8, 5 if arm == "adaptive" else 10),
            )
            for task in ("first", "second")
        ]
        for arm in ARMS
    }


def test_all_stages_and_failures_count_but_regressions_veto_savings():
    arms = _cases()
    for name, i in [("adaptive", 0), ("fixed_route", 1)]:
        arms[name][i] = replace(arms[name][i], completed_stages=2, verdict=False)
    report = compare_workflows(**arms)
    assert report["arms"]["adaptive"]["reported_tokens"] == 44
    assert report["adaptive_vs"]["fixed_route"] == {
        "gains": 1,
        "regressions": 1,
        "token_delta": 10,
        "resource_benefit": False,
    }
    assert "one revision" not in str(report) and "first" not in str(report)


@pytest.mark.parametrize(
    "values", [(1, 1), (1, None, 1), (1, True, 1), (1, 1, 0), (1, 1, 1, 1), (1, 1, 2**53)]
)
def test_incomplete_or_untrusted_usage_never_wins(values):
    arms = _cases()
    rows = arms["adaptive"]
    rows[0] = replace(rows[0], reported_tokens=values)
    report = compare_workflows(**arms)
    assert report["arms"]["adaptive"]["reported_tokens"] is None
    assert report["adaptive_vs"]["fixed_route"]["token_delta"] is None
    assert not report["adaptive_vs"]["no_memory"]["resource_benefit"]


def test_unverified_or_incomplete_workflow_cannot_count_as_success():
    arms = _cases()
    rows = arms["adaptive"]
    rows[0] = replace(rows[0], verdict=None)
    rows[1] = replace(rows[1], completed_stages=2)
    report = compare_workflows(**arms)
    assert report["arms"]["adaptive"]["verified"] == 0
    assert report["adaptive_vs"]["fixed_route"]["token_delta"] is None


@pytest.mark.parametrize("field", ["scope", "workload", "decision", "episode", "previous_failure"])
def test_mismatched_scope_replay_and_foreign_lessons_are_rejected(field):
    arms = _cases()
    rows = arms["adaptive"]
    value = {
        "scope": "other",
        "workload": "unpaired",
        "previous_failure": arms["fixed_route"][0].decision,
    }.get(field, getattr(rows[0], field))
    rows[1] = replace(rows[1], **{field: value})
    with pytest.raises(InvalidInputError):
        compare_workflows(**arms)


def test_missing_control_or_memory_in_control_is_rejected():
    arms = _cases()
    rows = arms["no_memory"]
    rows[0] = replace(rows[0], verdict=False, completed_stages=2)
    rows[1] = replace(rows[1], previous_failure=rows[0].decision)
    with pytest.raises(InvalidInputError):
        compare_workflows(**arms)
    rows.pop()
    with pytest.raises(InvalidInputError):
        compare_workflows(**arms)
