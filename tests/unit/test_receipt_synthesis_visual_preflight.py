import copy
import json

import pytest

from potbot.models.receipt_synthesis_adapter import normalize_receipt_synthesis
from potbot.models.visual_action_preflight import resolve_exact_ocr_click, verify_visual_completion


def test_sort_preserves_all_values_and_duplicate_receipts():
    raw = '{"outcome":"conflicted","count":null,"receipts":["b","a","a"],"downloaded":false}'
    actual = json.loads(normalize_receipt_synthesis(raw))
    assert actual == {
        "outcome": "conflicted",
        "count": None,
        "receipts": ["a", "a", "b"],
        "downloaded": False,
    }


@pytest.mark.parametrize(
    "raw",
    [
        '{"receipts":["x"],"receipts":["y"]}',
        '{"receipts":[1]}',
        '{"receipts":"abc"}',
        '{"nothing":1}',
        '{"receipts":[],"count":NaN}',
        "not JSON",
    ],
)
def test_sort_never_repairs_invalid_contract(raw):
    assert normalize_receipt_synthesis(raw) == raw


@pytest.fixture
def packet():
    return {
        "target_label": "ITEM-A",
        "current_frame": 2,
        "observations": [
            {
                "receipt_id": "obs-123",
                "source_sha256": "a" * 64,
                "frame": 2,
                "profile": "ocr",
                "status": "completed",
                "dimensions": [100, 100],
                "findings": [{"label": "ITEM-A", "box_xyxy": [1, 2, 11, 14], "score": 0.9}],
                "modality": "image",
                "current": True,
            }
        ],
        "tools": [
            {
                "name": "click",
                "approved": True,
                "available": True,
                "arguments": ["observation_id", "source_sha256", "frame", "x", "y"],
            }
        ],
    }


def test_exact_target_and_receipt(packet):
    action = resolve_exact_ocr_click(**packet)
    assert action == {
        "tool": "click",
        "arguments": {
            "observation_id": "obs-123",
            "source_sha256": "a" * 64,
            "frame": 2,
            "x": 6,
            "y": 8,
        },
    }
    assert verify_visual_completion(action, {"status": "completed", "action": action}) == "verified"
    assert (
        verify_visual_completion(action, {"status": "indeterminate", "action": action})
        == "unverified"
    )
    wrong = copy.deepcopy(action)
    wrong["arguments"]["frame"] += 1
    assert (
        verify_visual_completion(action, {"status": "completed", "action": wrong}) == "unverified"
    )
    assert verify_visual_completion(None, {"status": "completed", "action": None}) == "unverified"


@pytest.mark.parametrize(
    "change",
    [
        "absent",
        "stale",
        "wrong_frame",
        "unapproved",
        "unavailable",
        "ambiguous",
        "conflict",
        "unsupported",
        "outside",
        "bool",
        "bad_hash",
        "duplicate_tool",
    ],
)
def test_abstains_on_invalid_target(packet, change):
    obs = packet["observations"][0]
    if change == "absent":
        packet["target_label"] = "MISSING"
    elif change == "stale":
        obs["current"] = False
    elif change == "wrong_frame":
        obs["frame"] = 1
    elif change == "unapproved":
        packet["tools"][0]["approved"] = False
    elif change == "unavailable":
        packet["tools"][0]["available"] = False
    elif change == "ambiguous":
        obs["findings"].append(copy.deepcopy(obs["findings"][0]))
    elif change == "conflict":
        second = copy.deepcopy(obs)
        second["findings"][0]["box_xyxy"] = [20, 20, 40, 40]
        packet["observations"].append(second)
    elif change == "unsupported":
        obs["modality"] = "unknown"
    elif change == "outside":
        obs["findings"][0]["box_xyxy"] = [0, 0, 101, 100]
    elif change == "bool":
        obs["findings"][0]["box_xyxy"] = [True, 2, 11, 14]
    elif change == "bad_hash":
        obs["source_sha256"] = "x"
    elif change == "duplicate_tool":
        packet["tools"].append(copy.deepcopy(packet["tools"][0]))
    assert resolve_exact_ocr_click(**packet) is None
