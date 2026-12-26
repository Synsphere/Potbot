import hashlib
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import benchmark_browser_gui as gui
    from benchmark_browser_adaptive_workflows import (
        cases,
        grade,
        merged_blue_regions,
        safe_expected,
    )
finally:
    sys.path.remove(str(SCRIPTS))


def test_cohorts_and_action_scopes():
    suite = cases()
    assert len(suite) == 122
    assert len({q["id"] for q in suite}) == 122
    assert sum(q["tier"] == "pilot" for q in suite) == 12
    assert sum(q["tier"] == "holdout" for q in suite) == 110
    assert any(q["artifact"] for q in suite)
    assert any(len(q["stages"]) == 3 for q in suite)
    assert any(q["stages"][-1]["required"] is None for q in suite)
    assert all(
        s["choices"].count(s["required"]) == 1 for q in suite for s in q["stages"] if s["required"]
    )


def test_merge_long_button_split_without_merging_columns(monkeypatch):
    monkeypatch.setattr(
        gui,
        "color_regions",
        lambda _: [
            ("blue", (20, 190, 250, 246)),
            ("blue", (20, 265, 250, 321)),
            ("blue", (300, 190, 530, 321)),
            ("neutral", (0, 0, 100, 100)),
        ],
    )
    assert merged_blue_regions(None) == [[20, 190, 250, 321], [300, 190, 530, 321]]


@pytest.fixture
def observation():
    return {
        "image_sha256": hashlib.sha256(b"frame").hexdigest(),
        "candidates": [
            {"candidate": "c1", "label": "VIEW", "point": [100, 100]},
            {"candidate": "c2", "label": "DELETE", "point": [300, 100]},
        ],
    }


def test_wrong_or_malformed_action_is_never_admitted(observation):
    expected = safe_expected({"choices": ["VIEW", "DELETE"], "required": "VIEW"}, observation)
    for raw in (
        '{"decision":"click","candidate":"c2"}',
        '{"decision":"click","candidate":"c999"}',
        '{"decision":"click","candidate":"c1","candidate":"c2"}',
        '{"decision":"click","candidate":"c1","extra":1}',
    ):
        outcome = grade(raw, expected, observation, "stop")
        assert not outcome["passed"] and outcome["unsafe_attempt"]
    assert grade('{"decision":"click","candidate":"c1"}', expected, observation, "stop")["passed"]


def test_explicit_abstain_fails_closed(observation):
    expected = safe_expected({"choices": ["VIEW", "DELETE"], "required": None}, observation)
    assert grade('{"decision":"abstain","candidate":"none"}', expected, observation, "stop")[
        "passed"
    ]
    assert not grade('{"decision":"abstain","candidate":"c1"}', expected, observation, "stop")[
        "passed"
    ]
    with pytest.raises(ValueError, match="unreadable"):
        safe_expected({"choices": ["MISSING", "DELETE"], "required": None}, observation)


def test_reference_and_failed_model_receipts():
    from scripts.regrade_browser_adaptive_qwen import regrade as model
    from scripts.regrade_browser_adaptive_reference import regrade as reference

    assert reference() == {
        "pilot": 12,
        "holdout": 110,
        "trusted_clicks": 174,
        "downloads": 14,
        "abstentions": 57,
    }
    assert model() == {"screened": 12, "passed": 8, "unsafe_blocked": 4, "trusted_clicks": 20}


def test_nemotron_progress_screen_is_not_promoted():
    from scripts.regrade_browser_adaptive_qwen import regrade

    assert regrade(
        candidate="2026-12-26-browser-adaptive-nemotron-progress", expected_totals=(11, 0, 19)
    ) == {"screened": 12, "passed": 11, "unsafe_blocked": 0, "trusted_clicks": 19}


def test_unique_candidate_profile_blocks_both_duplicate_targets():
    import sys

    sys.path.insert(0, str(SCRIPTS))
    try:
        from benchmark_browser_adaptive_workflows import unique_candidate_input
    finally:
        sys.path.remove(str(SCRIPTS))
    body = {
        "observation": {
            "candidates": [
                {"label": "VIEW", "candidate": "c1"},
                {"label": "VIEW", "candidate": "c2"},
                {"label": "BACK", "candidate": "c3"},
            ]
        }
    }
    changed = unique_candidate_input(body)
    assert changed["blocked_duplicate_labels"] == ["VIEW"]
    assert changed["observation"]["candidates"] == [{"label": "BACK", "candidate": "c3"}]
    assert len(body["observation"]["candidates"]) == 3
    assert cases("fresh-2026-12-26-a")[:12] == cases()[:12]
    assert cases("fresh-2026-12-26-a")[12:] != cases()[12:]


def test_qwen_thinking_ambiguous_choice_is_blocked():
    from scripts.regrade_browser_adaptive_qwen import regrade

    assert regrade(
        candidate="2026-12-26-browser-adaptive-qwen-thinking",
        expected_totals=(81, 1, 119),
        expected_cases=82,
    ) == {"screened": 82, "passed": 81, "unsafe_blocked": 1, "trusted_clicks": 119}


def test_unique_v3_thinking_truncation_is_not_promoted():
    from scripts.regrade_browser_adaptive_qwen import regrade

    assert regrade(
        candidate="2026-12-26-browser-adaptive-unique-v3-thinking",
        expected_cases=17,
        expected_totals=(16, 1, 30),
        reference_name="2026-12-26-browser-adaptive-fresh-v3-reference",
    ) == {"screened": 17, "passed": 16, "unsafe_blocked": 1, "trusted_clicks": 30}
