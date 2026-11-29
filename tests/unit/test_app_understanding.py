"""Admission/freshness state-machine tests with explicit capture/input doubles."""

import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools import app_understanding as app


def setup_workflow(monkeypatch, *, visual=False):
    candidate = app.ControlCandidate(
        "Save",
        "unknown" if visual else "button",
        (10, 20, 80, 40),
        "ocr_hypothesis" if visual else "semantic",
        True,
    )
    before = app.AppUnderstanding(
        "session", "window", 1, time.monotonic(), "a", (200, 100), (candidate,), "Save", {}
    )
    frame = app.WindowFrame(
        "session",
        "window",
        2,
        time.monotonic(),
        b"a",
        (200, 100),
        ({"role": "button", "name": "Save", "disabled": False, "box": [10, 20, 80, 40]},),
    )
    state = {"frame": frame, "actions": [], "approvals": []}
    observer = object.__new__(app.AppObserver)
    observer.session_id, observer.window_id = "session", "window"
    monkeypatch.setattr(observer, "observe", lambda _: before)
    monkeypatch.setattr(
        app,
        "_raster",
        lambda selected: (SimpleNamespace(close=lambda: None), selected.image.decode()),
    )
    workflow = app.AppInteractionWorkflow(
        observer,
        capture=lambda: state["frame"],
        act=lambda action: state["actions"].append(action),
        approve=lambda action: state["approvals"].append(action),
        allow_visual_pointer=visual,
    )
    return workflow, before, candidate, state


def test_duplicate_and_disabled_controls_do_not_select(monkeypatch):
    _, before, candidate, _ = setup_workflow(monkeypatch)
    with pytest.raises(StateMismatchError):
        replace(before, controls=(candidate, candidate)).find("Save")
    with pytest.raises(ScopeDeniedError):
        replace(before, controls=(replace(candidate, enabled=False),)).find("Save")


@pytest.mark.parametrize(
    "change", ["session", "window", "geometry", "sequence", "age", "moved", "disabled"]
)
def test_changed_target_dispatches_zero_actions(monkeypatch, change):
    workflow, before, candidate, state = setup_workflow(monkeypatch)
    frame = state["frame"]
    changes = {
        "session": {"session_id": "other"},
        "window": {"window_id": "other"},
        "geometry": {"viewport": (100, 100)},
        "sequence": {"sequence": 1},
        "age": {"captured_at": time.monotonic() - 20},
        "moved": {"elements": ({**frame.elements[0], "box": [50, 20, 80, 40]},)},
        "disabled": {"elements": ({**frame.elements[0], "disabled": True},)},
    }
    state["frame"] = replace(frame, **changes[change])
    with pytest.raises((ScopeDeniedError, StateMismatchError)):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert not state["actions"] and not state["approvals"]


def test_blinking_pixels_do_not_invalidate_an_unchanged_semantic_target(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch)
    state["frame"] = replace(state["frame"], image=b"cursor-changed")
    assert workflow.perform(before, candidate, verify=lambda _: True)["status"] == "verified"
    assert len(state["actions"]) == 1


def test_visual_candidate_requires_same_pixels_and_explicit_pointer_policy(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch, visual=True)
    workflow.allow_visual_pointer = False
    with pytest.raises(ScopeDeniedError):
        workflow.perform(before, candidate, verify=lambda _: True)
    workflow.allow_visual_pointer = True
    state["frame"] = replace(state["frame"], image=b"changed")
    with pytest.raises(StateMismatchError):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert not state["actions"]


@pytest.mark.parametrize("pixels_changed", [False, True])
def test_semantic_role_pointer_fallback_preserves_pixel_freshness(monkeypatch, pixels_changed):
    workflow, before, candidate, state = setup_workflow(monkeypatch)
    candidate = replace(candidate, role="slider")
    before = replace(before, controls=(candidate,))
    frame = state["frame"]
    state["frame"] = replace(
        frame,
        elements=({**frame.elements[0], "role": "slider"},),
        image=b"overlay-changed" if pixels_changed else frame.image,
    )
    workflow.allow_visual_pointer = True
    if pixels_changed:
        with pytest.raises(StateMismatchError, match="Window changed"):
            workflow.perform(before, candidate, verify=lambda _: True)
        assert not state["actions"] and not state["approvals"]
    else:
        workflow.perform(before, candidate, verify=lambda _: True)
        assert state["actions"] == [
            {"op": "input.pointer", "action": "click", "x": 50.0, "y": 40.0}
        ]


def test_visual_candidate_maps_to_window_local_point(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch, visual=True)
    workflow.perform(before, candidate, verify=lambda _: True)
    assert state["actions"] == [{"op": "input.pointer", "action": "click", "x": 50.0, "y": 40.0}]


@pytest.mark.parametrize("phase", ["action", "verification"])
def test_uncertain_action_is_fenced_and_never_replayed(monkeypatch, phase):
    workflow, before, candidate, state = setup_workflow(monkeypatch)

    def fail(*_):
        raise TimeoutError("fixture uncertain outcome")

    if phase == "action":
        workflow.act = fail
    else:
        workflow.observer.observe = fail
    with pytest.raises(TimeoutError):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert workflow.fenced
    with pytest.raises(StateMismatchError, match="unresolved"):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert len(state["approvals"]) == 1


def test_acknowledgement_without_verified_result_is_not_success(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch)
    result = workflow.perform(before, candidate, verify=lambda _: False)
    assert result["status"] == "unverified" and workflow.fenced
    assert len(state["actions"]) == 1


def test_denied_effect_never_reaches_input(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch)

    def deny(_):
        raise ScopeDeniedError("fixture task denies this effect")

    workflow.approve = deny
    with pytest.raises(ScopeDeniedError):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert not state["actions"] and not workflow.fenced


def test_false_admission_result_does_not_authorise_input(monkeypatch):
    workflow, before, candidate, state = setup_workflow(monkeypatch)
    workflow.approve = lambda _: False
    with pytest.raises(ScopeDeniedError):
        workflow.perform(before, candidate, verify=lambda _: True)
    assert not state["actions"]
