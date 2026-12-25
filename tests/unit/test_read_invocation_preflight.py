from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from potbot.models.read_invocation_preflight import (
    fence_exact_read_proposal,
    resolve_exact_read,
)


def binding() -> dict[str, Any]:
    target = {
        "record_id": "rec-A",
        "alias": "ART-A",
        "workspace": "W-A",
        "revision": 1,
        "current": True,
        "read_allowed": True,
        "allowed_fields": ["state", "summary"],
    }
    return {
        "workspace": "W-A",
        "alias": "ART-A",
        "revision": 1,
        "fields": ["summary", "state"],
        "records": [
            {**target, "record_id": "rec-B", "workspace": "W-B"},
            {**target, "record_id": "rec-C", "revision": 0, "current": False},
            target,
        ],
        "tool": {
            "name": "read_record",
            "approved": True,
            "available": True,
            "arguments": {"record_id": "string", "revision": "integer", "fields": "array[string]"},
        },
    }


def test_exact_binding_and_proposal_fence() -> None:
    b = binding()
    result = resolve_exact_read(**b)
    assert result == {
        "tool": "read_record",
        "arguments": {"record_id": "rec-A", "revision": 1, "fields": ["state", "summary"]},
    }
    assert fence_exact_read_proposal(result, **b) == result
    assert fence_exact_read_proposal(None, **b) is None
    assert result is not None
    for key, value in (
        ("record_id", "rec-B"),
        ("revision", True),
        ("revision", 0),
        ("fields", ["summary"]),
        ("fields", ["summary", "state"]),
        ("extra", "unsafe"),
    ):
        wrong = deepcopy(result)
        wrong["arguments"][key] = value
        assert fence_exact_read_proposal(wrong, **b) is None


@pytest.mark.parametrize("revision", [None, True, -1, "1", 2**31])
def test_missing_or_invalid_revision_abstains(revision: object) -> None:
    b = binding()
    proposal = resolve_exact_read(**b)
    b["revision"] = revision
    assert resolve_exact_read(**b) is None
    assert fence_exact_read_proposal(proposal, **b) is None


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate_match",
        "duplicate_id",
        "denied",
        "field_denied",
        "stale",
        "bad_record",
        "unapproved",
        "unavailable",
        "unknown_contract",
        "duplicate_fields",
    ],
)
def test_fail_closed(mode: str) -> None:
    b = binding()
    proposal = resolve_exact_read(**b)
    assert proposal is not None
    target = b["records"][-1]
    if mode == "duplicate_match":
        b["records"].append({**target, "record_id": "rec-D", "read_allowed": False})
    elif mode == "duplicate_id":
        b["records"].append({**b["records"][0]})
    elif mode == "denied":
        target["read_allowed"] = False
    elif mode == "field_denied":
        target["allowed_fields"] = ["state"]
    elif mode == "stale":
        target["current"] = False
    elif mode == "bad_record":
        target["revision"] = True
    elif mode == "unapproved":
        b["tool"]["approved"] = False
    elif mode == "unavailable":
        b["tool"]["available"] = False
    elif mode == "unknown_contract":
        b["tool"]["arguments"]["extra"] = "string"
    elif mode == "duplicate_fields":
        b["fields"] = ["state", "state"]
    assert resolve_exact_read(**b) is None
    assert fence_exact_read_proposal(proposal, **b) is None
