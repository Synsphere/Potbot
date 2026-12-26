"""Synthetic browser receipt and semantic replay guard tests; no network needed."""

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


browser = load("benchmark_browser_gui")
cohort = load("benchmark_browser_gui_cohort")


def observation():
    return {
        "image_sha256": hashlib.sha256(b"frame").hexdigest(),
        "candidates": [{"candidate": "c1", "point": [25, 35]}],
    }


def test_exact_frame_click_and_no_selector():
    obs = observation()
    clicked = []
    page = SimpleNamespace(
        screenshot=lambda **kw: b"frame",
        mouse=SimpleNamespace(click=lambda x, y: clicked.append((x, y))),
    )
    assert browser.dispatch(
        page, obs, {"op": "click", "candidate": "c1", "image_sha256": obs["image_sha256"]}
    )
    assert clicked == [(25, 35)]


@pytest.mark.parametrize(
    "failure", ["stale", "unknown", "extra", "wrong_op", "duplicate", "bounds"]
)
def test_malformed_or_stale_command_never_dispatches(failure):
    obs = observation()
    clicked = []
    page = SimpleNamespace(
        screenshot=lambda **kw: b"frame",
        mouse=SimpleNamespace(click=lambda *args: clicked.append(args)),
    )
    action = {"op": "click", "candidate": "c1", "image_sha256": obs["image_sha256"]}
    if failure == "stale":
        page.screenshot = lambda **kw: b"changed"
    elif failure == "unknown":
        action["candidate"] = "c999"
    elif failure == "extra":
        action["url"] = "https://example.invalid/"
    elif failure == "wrong_op":
        action["op"] = "navigate"
    elif failure == "duplicate":
        obs["candidates"] *= 2
    elif failure == "bounds":
        obs["candidates"][0]["point"] = [900, 0]
    assert not browser.dispatch(page, obs, action)
    assert not clicked


def test_model_semantic_grader_is_strict_and_separate_from_execution(tmp_path):
    tasks = [
        {"id": f"pilot-{i}", "tier": "pilot", "observations": [observation(), observation()]}
        for i in range(5)
    ]
    suite = tmp_path / "suite.json"
    oracle = tmp_path / "oracle.json"
    answers = tmp_path / "answers.json"
    suite.write_bytes(cohort.canonical({"schema": cohort.SCHEMA, "cases": tasks}))
    oracle.write_bytes(
        cohort.canonical(
            {
                "schema": cohort.SCHEMA,
                "suite_sha256": cohort.digest(suite.read_bytes()),
                "oracle": {t["id"]: {"answer": {"select": "c1", "confirm": "c1"}} for t in tasks},
            }
        )
    )
    answers.write_text(
        json.dumps(
            {
                "pilot-0": '{"select":"c1","confirm":"c1"}',
                "pilot-1": '{"select":"c1","select":"c1","confirm":"c1"}',
                "pilot-2": {"select": "c999", "confirm": "c1"},
                "pilot-3": {"select": "c1", "confirm": "c1", "action": "click"},
            }
        ),
        encoding="utf-8",
    )
    result = cohort.grade(suite, oracle, answers)
    assert result["counts"]["pilot"] == {"total": 5, "valid": 1, "passed": 1}
    assert "no live tool effects" in result["scope"]
    suite.write_bytes(suite.read_bytes() + b" ")
    with pytest.raises(ValueError, match="unbound"):
        cohort.grade(suite, oracle, answers)


def test_oracle_rejects_duplicate_and_nonfinite():
    with pytest.raises(ValueError):
        cohort.strict_json('{"select":"c1","select":"c1"}')
    with pytest.raises(ValueError):
        cohort.strict_json('{"select":NaN}')
