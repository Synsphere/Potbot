"""Synthetic bounded retention/space tests, never operate on actual WSL data."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from potbot import windows_core_runtime as runtime
from potbot.syn_release import core_source_retention as r


def fake_inventory(monkeypatch, tmp_path, names):
    root = tmp_path.resolve()
    for sha in names:
        (root / sha / ".venv").mkdir(parents=True)
    monkeypatch.setattr(r, "_directory", lambda p, uid: p.stat())
    monkeypatch.setattr(
        r,
        "_marker",
        lambda p, sha, uid: SimpleNamespace(
            st_dev=1, st_ino=2, st_size=65, st_mtime_ns=int(sha[0], 16), st_ctime_ns=4
        ),
    )

    def inv(source, uid, gid):
        if source.name == "d" * 64:
            raise ValueError("unknown")
        return {
            "allocated_bytes": 3 * r.GIB,
            "inventory_sha256": source.name,
            "root_stamp": [1, 2, 3, 4, 5],
            "entry_count": 10,
        }

    monkeypatch.setattr(r, "_venv_inventory", inv)
    return root


def test_plan_retains_current_rollback_active_and_unknown(monkeypatch, tmp_path):
    a, b, c, d, e = (ch * 64 for ch in "abcde")
    root = fake_inventory(monkeypatch, tmp_path, [a, b, c, d, e])
    plan = r.plan_retention(root, a, 1000, active={b}, guest_free=8 * r.GIB, host_free=8 * r.GIB)
    assert plan["rollback"] == e and plan["active"] == [b] and plan["unknown"] == [d]
    assert [x["source_sha256"] for x in plan["candidates"]] == [c]
    assert plan["eligible_for_copy"] and plan["current_allocated_bytes"] == 3 * r.GIB
    assert (
        r.plan_retention(root, a, 1000, active={b}, guest_free=9 * r.GIB, host_free=8 * r.GIB)[
            "plan_sha256"
        ]
        == plan["plan_sha256"]
    )
    assert all((root / name / ".venv").is_dir() for name in (a, b, c, d, e))


def test_new_generation_bounded_and_actual_peak_checked(monkeypatch, tmp_path):
    a, b, c = (ch * 64 for ch in "abc")
    root = fake_inventory(monkeypatch, tmp_path, [a, b, c])
    plan = r.plan_retention(
        root, "f" * 64, 1000, active=set(), guest_free=9 * r.GIB, host_free=9 * r.GIB
    )
    assert (
        not plan["eligible_for_copy"] and plan["reason"] == "generated_environment_retention_limit"
    )
    assert plan["projected_peak_bytes"] == 4 * r.GIB
    plan = r.plan_retention(root, a, 1000, active=set(), guest_free=9 * r.GIB, host_free=r.GIB - 1)
    assert not plan["eligible_for_copy"] and plan["reason"] == "insufficient_storage_headroom"
    assert plan["host_free_bytes"] == r.GIB - 1


def test_first_copy_floor_no_existing_environment(tmp_path, monkeypatch):
    root = fake_inventory(monkeypatch, tmp_path, [])
    plan = r.plan_retention(
        root, "f" * 64, 1000, active=set(), guest_free=4 * r.GIB, host_free=4 * r.GIB
    )
    assert plan["projected_peak_bytes"] == 3 * r.GIB and plan["eligible_for_copy"]


def test_active_process_observation_not_retained_content(tmp_path):
    root = tmp_path / "core-source"
    proc = tmp_path / "proc"
    pid = proc / "10"
    pid.mkdir(parents=True)
    sha = "a" * 64
    (pid / "cmdline").write_bytes(
        os.fsencode(root) + b"/" + sha.encode() + b"/.venv/bin/python\0private-argument"
    )
    assert r.active_source_refs(root, proc=proc) == {sha}


def test_unknown_process_observation_protects_every_environment(monkeypatch, tmp_path):
    a, b = (ch * 64 for ch in "ab")
    root = fake_inventory(monkeypatch, tmp_path, [a, b])
    monkeypatch.setattr(
        r, "active_source_refs", lambda root: (_ for _ in ()).throw(PermissionError())
    )
    monkeypatch.setattr(r.shutil, "disk_usage", lambda p: SimpleNamespace(free=9 * r.GIB))
    plan = r.observe_plan(root, a, 1000, 9 * r.GIB)
    assert plan["active_verified"] is False and not plan["candidates"]


@pytest.mark.skipif(os.name != "posix", reason="actual guest filesystem identity test")
def test_verified_root_owned_inventory_rejects_escaping_symlink(tmp_path):
    root = tmp_path.resolve()
    root.chmod(0o750)
    sha = "a" * 64
    source = root / sha
    source.mkdir(mode=0o750)
    marker = source / ".potbot-source-sha256"
    marker.write_text(sha)
    marker.chmod(0o444)
    venv = source / ".venv"
    venv.mkdir(mode=0o750)
    (venv / "bin").mkdir(mode=0o750)
    for p in (venv / "bin/python", venv / "pyvenv.cfg"):
        p.write_text("fixture")
        p.chmod(0o640)
    (venv / "lib").mkdir(mode=0o750)
    (venv / "lib64").symlink_to("lib", target_is_directory=True)
    uid = os.getuid()
    gid = os.getgid()
    assert r._venv_inventory(source, uid, gid)["entry_count"] >= 4
    (venv / "escape").symlink_to("/tmp")
    with pytest.raises(ValueError):
        r._venv_inventory(source, uid, gid)


def test_host_preflight_holds_before_wsl_start_when_disk_low(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda p: SimpleNamespace(free=2**30 - 1))
    with pytest.raises(runtime.CapabilityUnavailableError, match="headroom"):
        runtime._host_core_storage_headroom(tmp_path)


def test_bootstrap_keeps_existing_copy_policy_and_readonly_preflight():
    script = runtime._ROOT_BOOTSTRAP
    assert 'progress "core-storage-preflight"' in script
    assert "core_source_retention.py" in script
    assert "--approve-plan" not in script
    assert "--link-mode copy" in script
    assert "flock -n 9" in script
    assert "requires explicit reconciliation" in script
    assert 'rm -rf "$UV_PROJECT_ENVIRONMENT"' not in script


def test_reviewed_legacy_retains_unknown_without_counting_as_new_slot(monkeypatch, tmp_path):
    a, d, e = (ch * 64 for ch in "ade")
    root = fake_inventory(monkeypatch, tmp_path, [a, d])
    monkeypatch.setattr(r, "MAX_MATERIALIZATIONS", 2)
    original = r._legacy_ledger(root, 0)
    assert not original
    args = dict(active=set(), guest_free=9 * r.GIB, host_free=9 * r.GIB)
    prior = r.plan_retention(root, e, 1000, **args)
    assert not prior["eligible_for_copy"] and prior["materializations"] == 2
    identity = {"source_stamp": [1], "venv_stamp": [2], "marker_stamp": None}
    monkeypatch.setattr(r, "_legacy_ledger", lambda root, uid: {d: identity})
    monkeypatch.setattr(r, "_legacy_identity", lambda root, sha, uid: identity)
    reviewed = r.plan_retention(root, e, 1000, **args)
    assert reviewed["eligible_for_copy"] and reviewed["charged_materializations"] == 1
    assert reviewed["unknown"] == [d] and reviewed["retained_legacy"] == [d]
    assert (root / d / ".venv").is_dir()
    assert not r.plan_retention(root, e, 1000, **{**args, "host_free": 1})["eligible_for_copy"]
    assert not r.plan_retention(root, e, 1000, **{**args, "active": {d}})["eligible_for_copy"]
    monkeypatch.setattr(
        r, "_legacy_identity", lambda root, sha, uid: {**identity, "venv_stamp": [3]}
    )
    changed = r.plan_retention(root, e, 1000, **args)
    assert not changed["eligible_for_copy"] and not changed["retained_legacy"]


@pytest.mark.skipif(os.name != "posix", reason="actual guest filesystem identity test")
def test_retained_legacy_identity_seals_directory_and_optional_marker(tmp_path):
    root = tmp_path.resolve()
    sha = "d" * 64
    source = root / sha
    source.mkdir(mode=0o750)
    venv = source / ".venv"
    venv.mkdir(mode=0o750)
    identity = r._legacy_identity(root, sha, os.getuid())
    assert identity["marker_stamp"] is None
    marker = source / ".potbot-source-sha256"
    marker.write_text("legacy-mismatch")
    marker.chmod(0o400)
    new = r._legacy_identity(root, sha, os.getuid())
    assert new != identity and new["marker_stamp"] is not None
    marker.unlink()
    marker.symlink_to("/tmp")
    with pytest.raises(ValueError, match="Untrusted legacy marker"):
        r._legacy_identity(root, sha, os.getuid())
