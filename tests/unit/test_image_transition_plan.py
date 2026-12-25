"""Migration planning never creates an image or changes the existing ledger."""

import hashlib
import sqlite3
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.sandbox_image_selection import ImageSelection
from potbot.tools.image_transition_plan import GIB, observe_transition
from potbot.tools.operator_cli import OperatorPaths


@pytest.fixture
def fixture(tmp_path):
    workspace = uuid4()
    ledger = tmp_path / "ledger.sqlite"
    home = tmp_path / "home"
    home.mkdir()
    image = tmp_path / "old-rootfs"
    image.mkdir()
    paths = OperatorPaths(
        workspace_id=workspace,
        image_digest="a" * 64,
        qualification_sha256="b" * 64,
        rootfs=image,
        home=home,
        model_staging=tmp_path / "staging",
        shared_models=tmp_path / "models",
        shared_tools=tmp_path / "tools",
        ai_config_dir=tmp_path / "ai",
        ai_history_dir=tmp_path / "history",
        controller_ledger=ledger,
    )
    with sqlite3.connect(ledger) as c:
        c.executescript(
            "CREATE TABLE workspace_image_pins(workspace_id,digest,build_commit,platform,revision,qualification_sha256,rootfs_path); CREATE TABLE leases(workspace_id,state,operation)"
        )
        c.execute(
            "INSERT INTO workspace_image_pins VALUES(?,?,?,?,?,?,?)",
            (str(workspace), "a" * 64, "c" * 40, "linux/amd64", 7, "b" * 64, str(image)),
        )
    current = ImageSelection("system-v1", "c" * 40, "a" * 64)
    target = ImageSelection("stemlab-metadata-v1", "d" * 40, "e" * 64)
    return paths, current, target


def plan(fixture, **kwargs):
    args = dict(
        compressed_bytes=GIB // 2, host_free_bytes=10 * GIB, active_jobs=0, grant_revision_count=2
    )
    args.update(kwargs)
    return observe_transition(*fixture, **args)


def test_planner_reports_only_preflight_and_retains_rollback(fixture):
    paths, *_ = fixture
    before = hashlib.sha256(paths.controller_ledger.read_bytes()).hexdigest()
    result = plan(fixture)
    assert result["status"] == "requires_operator_staging_decision"
    assert result["current_pin_revision"] == 7 and result["existing_identity_verified"]
    assert result["storage"]["minimum_free_bytes"] == 5 * GIB
    assert result["activation_authorized"] is False and result["changed_live_state"] is False
    assert result["image_change_required"] and result["existing_grant_revision_count"] == 2
    assert hashlib.sha256(paths.controller_ledger.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("held", ["active", "indeterminate"])
def test_held_lease_is_not_expired_or_reconciled(fixture, held):
    paths, *_ = fixture
    with sqlite3.connect(paths.controller_ledger) as c:
        c.execute("INSERT INTO leases VALUES(?,?,?)", (str(paths.workspace_id), held, "xpra.apps"))
    before = paths.controller_ledger.read_bytes()
    result = plan(fixture)
    assert "workspace_jobs_or_leases_held" in result["blockers"]
    assert result["held_lease_counts"][held] == 1
    assert result["held_lease_kinds"]["xpra"][held] == 1
    assert result["lease_recovery_paths"] == [
        "verified_owned_potbot_stop_then_start_for_xpra_recovery"
    ]
    assert result["lease_recovery_authorized"] is False
    assert paths.controller_ledger.read_bytes() == before


def test_mixed_held_leases_need_distinct_recovery_and_do_not_expose_operation(fixture):
    paths, *_ = fixture
    with sqlite3.connect(paths.controller_ledger) as c:
        c.executemany(
            "INSERT INTO leases VALUES(?,?,?)",
            [
                (str(paths.workspace_id), "indeterminate", "xpra.apps"),
                (str(paths.workspace_id), "indeterminate", "private-operation"),
                (str(uuid4()), "active", "xpra.apps"),
                (str(paths.workspace_id), "completed", "xpra.apps"),
            ],
        )
    before = paths.controller_ledger.read_bytes()
    result = plan(fixture, active_jobs=1, host_free_bytes=5 * GIB + 1)
    assert result["held_lease_counts"] == {"active": 0, "indeterminate": 2}
    assert result["held_lease_kinds"] == {
        "xpra": {"active": 0, "indeterminate": 1},
        "other": {"active": 0, "indeterminate": 1},
    }
    assert result["lease_recovery_paths"] == [
        "wait_for_or_reconcile_workspace_jobs",
        "verified_owned_potbot_stop_then_start_for_xpra_recovery",
        "trusted_operator_review_non_xpra_lease_outcomes",
    ]
    assert "private-operation" not in str(result)
    assert result["storage"]["estimated_headroom_bytes"] == 1
    assert result["lease_recovery_authorized"] is False
    assert paths.controller_ledger.read_bytes() == before


def test_insufficient_host_disk_and_busy_jobs_block(fixture):
    result = plan(fixture, host_free_bytes=GIB, active_jobs=1)
    assert set(result["blockers"]) == {
        "workspace_jobs_or_leases_held",
        "host_backing_disk_below_conservative_reserve",
    }
    assert result["status"] == "blocked"


def test_changed_pin_fences_transition(fixture):
    paths, current, target = fixture
    result = plan((replace(paths, image_digest="f" * 64), current, target))
    assert "current_image_pin_mismatch_or_unavailable" in result["blockers"]


def test_absent_ledger_and_unpinned_selection_never_created(fixture, tmp_path):
    paths, current, target = fixture
    absent = tmp_path / "absent.sqlite"
    with pytest.raises((ScopeDeniedError, FileNotFoundError)):
        plan((replace(paths, controller_ledger=absent), current, target))
    assert not absent.exists()
    with pytest.raises(ScopeDeniedError):
        plan((paths, ImageSelection("system-v1", "c" * 40), target))
    with pytest.raises(InvalidInputError):
        plan(fixture, host_free_bytes=-1)
