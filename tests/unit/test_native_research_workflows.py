"""Admission checks for measured native workflow responses and shared hardware."""

import json
from copy import deepcopy

import pytest

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.evaluation import native_research_workflows
from potbot.evaluation.full_benchmark import GeneratedResponseRejected
from potbot.evaluation.native_research_workflows import require_checkpoint, validate_native_response


def response():
    return {
        "model": "pinned",
        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
    }


def test_exact_native_response_admitted():
    validate_native_response(response(), "pinned")


@pytest.mark.parametrize(
    "change", ["alias", "truncated", "missing_usage", "boolean_usage", "extra_choice", "no_content"]
)
def test_native_response_cannot_be_mislabelled(change):
    value = deepcopy(response())
    if change == "alias":
        value["model"] = "another-model"
    elif change == "truncated":
        value["choices"][0]["finish_reason"] = "length"
    elif change == "missing_usage":
        value.pop("usage")
    elif change == "boolean_usage":
        value["usage"]["prompt_tokens"] = True
    elif change == "extra_choice":
        value["choices"].append(deepcopy(value["choices"][0]))
    else:
        value["choices"][0]["message"]["content"] = None
    with pytest.raises(GeneratedResponseRejected):
        validate_native_response(value, "pinned")


@pytest.mark.parametrize(
    "status,owner,exit_verified,socket_removed",
    [
        ("running", "research-chat-01a20eab", True, True),
        ("checkpointed", "other-owner", True, True),
        ("checkpointed", "research-chat-01a20eab", False, True),
        ("checkpointed", "research-chat-01a20eab", True, False),
    ],
)
def test_shared_hardware_requires_owned_checkpoint(
    tmp_path, status, owner, exit_verified, socket_removed
):
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "run_id": "original",
                "status": status,
                "models": [{"id": "model", "phase": "checkpointed"}],
            }
        )
    )
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"run_id": "original", "owner": owner}))
    model = tmp_path / "model"
    model.mkdir()
    (model / "runtime-shutdown.json").write_text(
        json.dumps({"exit_verified": exit_verified, "socket_removed": socket_removed})
    )
    with pytest.raises(StateMismatchError):
        require_checkpoint(
            {
                "campaign_state": str(state),
                "campaign_checkpoint_request": str(request),
                "campaign_output": str(tmp_path),
                "checkpointed_run_id": "original",
            }
        )


def test_awq_admission_failure_still_receives_compatible_cleanup_plan(tmp_path, monkeypatch):
    """Exercise the shared staging/cleanup contract without inventing inference."""
    source = tmp_path / "source"
    source.mkdir()
    (tmp_path / "output").mkdir()
    for name in ("catalog.json", "corpus.json"):
        (source / name).write_text(json.dumps({"cases": []}))
    monkeypatch.setattr(native_research_workflows, "require_checkpoint", lambda plan: {})

    class AdmissionControl:
        cleaned = False

        def __call__(self, model, plan):
            self.plan = plan
            raise CapabilityUnavailableError("Authored admission control; no model dispatched")

        def cleanup(self, model, overrides):
            # This field is consumed by the canonical NativeInputs AWQ cleanup.
            assert self.plan["output"] == str(tmp_path / "output")
            assert not overrides
            self.cleaned = True

    control = AdmissionControl()
    result = native_research_workflows.run_model(
        {
            "root": str(tmp_path),
            "source": str(source),
            "catalog": "catalog.json",
            "corpus": "corpus.json",
        },
        {"id": "awq-control", "name": "Authored cleanup control", "runtime": "vllm"},
        control,
        lambda row: None,
    )
    assert control.cleaned
    assert result["phase"] == "unavailable_or_interrupted"
    assert result["episodes"] == []
    assert result["generation_requests"] == 0
    assert result["model_performance_measured"] is False


def test_recovery_selection_excludes_the_already_completed_cell():
    catalog = {"cases": [{"case_id": "W01"}, {"case_id": "W02"}]}
    plan = {
        "selected_cells": [
            {"case_id": "W02", "interface": "guided"},
            {"case_id": "W01", "interface": "guided"},
            {"case_id": "W02", "interface": "raw"},
        ]
    }
    assert native_research_workflows.selected_research_cells(plan, catalog) == (
        ("W01", "guided"),
        ("W02", "raw"),
        ("W02", "guided"),
    )
    assert len(native_research_workflows.selected_research_cells({}, catalog)) == 4


@pytest.mark.parametrize(
    "cells",
    [
        [],
        [{"case_id": "W99", "interface": "raw"}],
        [{"case_id": "W01", "interface": "raw"}, {"case_id": "W01", "interface": "raw"}],
    ],
)
def test_recovery_selection_refuses_invalid_or_duplicate_cells(cells):
    with pytest.raises(StateMismatchError):
        native_research_workflows.selected_research_cells(
            {"selected_cells": cells}, {"cases": [{"case_id": "W01"}]}
        )
