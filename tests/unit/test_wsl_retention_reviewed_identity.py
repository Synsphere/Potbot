from copy import deepcopy

import pytest

from potbot.syn_release import core_source_retention as r

A, B, C, D = (ch * 64 for ch in "abcd")


def plan():
    selection = {
        "schema": "potbot.wsl-core-venv-retention/1",
        "current": A,
        "rollback": B,
        "active": [B],
        "active_verified": True,
        "unknown": [],
        "candidates": [{"source_sha256": C, "inventory_sha256": "original", "root_stamp": [1, 2]}],
    }
    return {**selection, "plan_sha256": r._digest(selection), "guest_free_bytes": 22}


def rehash(p):
    p["plan_sha256"] = r._digest({k: p[k] for k in r._PLAN_SELECTION_KEYS})


def test_exact_selected_identity_survives_unrelated_active_drift():
    original = plan()
    fresh = deepcopy(original)
    fresh["active"] = [B, D]
    rehash(fresh)
    assert fresh["plan_sha256"] != original["plan_sha256"]
    assert list(r.approved_entries(fresh, A, original["plan_sha256"], [C], original)) == [C]
    with pytest.raises(r.RetentionHeld, match="plan changed"):
        r.approved_entries(fresh, A, original["plan_sha256"], [C], None)


@pytest.mark.parametrize(
    "change", ["active", "rollback", "unknown", "stamp", "inventory", "unverified"]
)
def test_changed_or_protected_approved_candidate_blocks(change):
    original = plan()
    fresh = deepcopy(original)
    if change in ("active", "rollback", "unknown"):
        fresh["candidates"] = []
        fresh[change] = C if change == "rollback" else [C]
    elif change == "stamp":
        fresh["candidates"][0]["root_stamp"] = [1, 3]
    elif change == "inventory":
        fresh["candidates"][0]["inventory_sha256"] = "changed"
    else:
        fresh["active_verified"] = False
    rehash(fresh)
    with pytest.raises(r.RetentionHeld):
        r.approved_entries(fresh, A, original["plan_sha256"], [C], original)


def test_never_authorizes_new_candidate():
    original = plan()
    fresh = deepcopy(original)
    fresh["candidates"].append({"source_sha256": D, "inventory_sha256": "new"})
    rehash(fresh)
    with pytest.raises(r.RetentionHeld, match="not in the approved"):
        r.approved_entries(fresh, A, original["plan_sha256"], [D], original)


@pytest.mark.parametrize("change", ["current", "digest", "contents", "active"])
def test_rejects_tampered_approval(change):
    original = plan()
    expected = original["plan_sha256"]
    fresh = deepcopy(original)
    if change == "current":
        original["current"] = D
    elif change == "digest":
        original["plan_sha256"] = D
    elif change == "contents":
        original["candidates"][0]["root_stamp"] = [1, 3]
    else:
        original["active_verified"] = False
    with pytest.raises(r.RetentionHeld, match="identity differs"):
        r.approved_entries(fresh, A, expected, [C], original)


def test_mixed_fresh_protects_changed_row_and_retains_only_exact_approved_row():
    original = plan()
    original["candidates"].append({"source_sha256": D, "inventory_sha256": "old"})
    rehash(original)
    fresh = deepcopy(original)
    fresh["candidates"][1]["inventory_sha256"] = "changed"
    rehash(fresh)
    assert list(r.approved_entries(fresh, A, original["plan_sha256"], [C, D], original)) == [C]
