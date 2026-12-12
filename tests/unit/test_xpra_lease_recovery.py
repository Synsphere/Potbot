"""Exercise recovery with the real SQLite ledger and a fixture cgroup tree."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.tools import xpra_lease_recovery as recovery
from potbot.tools.workspace_concurrency import AccessRequest, AccessResource, WorkspaceLeaseLedger


@pytest.fixture
def rig(tmp_path, monkeypatch):
    home, private, image = (tmp_path / part for part in ("home", "private", "image"))
    for path in (home, private, image):
        path.mkdir()
    ledger = WorkspaceLeaseLedger(private / "leases.sqlite", workspace_home=home)
    workspace, principal, boot = uuid4(), uuid4(), uuid4()
    pin = dict(
        digest="a" * 64,
        image_ref="example@sha256:" + "a" * 64,
        build_commit="b" * 40,
        platform="linux/amd64",
        rootfs_path=image,
        qualification_sha256="c" * 64,
    )
    ledger.pin_image(workspace, **pin)
    cgroups = tmp_path / "system.slice" / "potbot-scoped-worker-cgroups.service"
    cgroups.mkdir(parents=True)
    (cgroups / "keeper").mkdir()
    (cgroups / "keeper" / "cgroup.events").write_text("populated 1\n")
    (cgroups / "cgroup.procs").touch()
    monkeypatch.setattr(recovery, "kernel_boot_id", lambda: boot)
    receipts = private / "xpra-lease-recovery"
    written = []
    if os.name == "nt":
        # The production writer uses Linux dirfd/fsync. The ledger and exact
        # receipt contents are still exercised on Windows. Linux fixtures
        # independently exercise kernel file parsing and the real writer.
        def retain(directory, generation, data):
            assert directory == receipts
            written.append(data)
            return hashlib.sha256(data).hexdigest()

        monkeypatch.setattr(recovery, "_retain_receipt", retain)
        monkeypatch.setattr(recovery, "require_quiet_worker_scopes", lambda _root: 0)
    return SimpleNamespace(**locals())


def request(rig, operation="xpra.apps", *, workspace=None, principal=None):
    return AccessRequest(
        workspace or rig.workspace,
        principal or rig.principal,
        operation,
        "xpra-" + uuid4().hex,
        "unknown",
        (AccessResource("workspace", "*", "write"), AccessResource("shared_tool", "*", "read")),
        rig.pin["digest"],
    )


def recover(rig, *, stopped=False):
    return recovery.recover_stopped_xpra_leases(
        rig.ledger,
        rig.workspace,
        rig.principal,
        worker_cgroups=rig.cgroups,
        distro_was_stopped=stopped,
    )


@pytest.mark.parametrize("case", ["legacy_fault_cold", "unexpired_cold", "unexpired_new_boot"])
def test_verified_restart_reconciles_only_xpra_and_allows_image_pin(rig, case):
    prior_boot = uuid4() if case == "unexpired_new_boot" else None
    original = rig.ledger.claim(request(rig), ttl_seconds=300, xpra_boot_id=prior_boot)
    prior_result = None
    if case == "legacy_fault_cold":
        prior_result = "d" * 64
        rig.ledger.finish(original, result_sha256=prior_result, uncertain=True)
    with pytest.raises(StateMismatchError):
        rig.ledger.pin_image(rig.workspace, **rig.pin, expected_revision=1)
    assert recover(rig, stopped=case != "unexpired_new_boot") == (original.generation,)
    assert recover(rig, stopped=True) == ()  # no duplicate evidence or replay
    assert rig.ledger.active(rig.workspace) == []
    assert rig.ledger.pin_image(rig.workspace, **rig.pin, expected_revision=1) == 2
    if os.name == "nt":
        [payload] = rig.written
    else:
        [path] = rig.receipts.iterdir()
        assert path.stat().st_mode & 0o777 == 0o600
        payload = path.read_bytes()
    receipt = json.loads(payload)
    assert receipt["lease_id"] == original.lease_id
    assert receipt["previous_state"] == ("indeterminate" if prior_result else "active")
    assert receipt["previous_result_sha256"] == prior_result
    assert receipt["audit_outcome"] == "not_certified" and receipt["effect_replayed"] is False
    assert receipt["stop_proof"] == (
        "kernel_boot_changed" if prior_boot else "owned_wsl_distro_observed_stopped_before_startup"
    )
    assert original.token not in payload.decode()
    with sqlite3.connect(rig.ledger.path) as db:
        assert db.execute("SELECT state,result_sha256 FROM leases").fetchall() == [
            ("reconciled", hashlib.sha256(payload).hexdigest())
        ]


@pytest.mark.parametrize("with_boot", (False, True))
def test_same_boot_with_no_verified_stop_leaves_lease_untouched(rig, with_boot):
    lease = rig.ledger.claim(request(rig), xpra_boot_id=rig.boot if with_boot else None)
    rig.ledger.finish(lease, result_sha256="d" * 64, uncertain=True)
    assert recover(rig) == ()
    assert rig.ledger.active(rig.workspace)[0]["state"] == "indeterminate"


@pytest.mark.parametrize("condition", ["worker", "launcher", "bad_kernel_data", "missing_root"])
@pytest.mark.skipif(os.name == "nt", reason="Read actual cgroup event format with Linux file flags")
def test_no_recovery_without_quiescent_worker_scopes(rig, condition):
    lease = rig.ledger.claim(request(rig), xpra_boot_id=uuid4())
    if condition == "missing_root":
        rig.cgroups = rig.cgroups / "missing"
    else:
        group = (
            rig.cgroups.parent / "potbot-scoped-worker@42.service"
            if condition == "launcher"
            else rig.cgroups / uuid4().hex
        )
        group.mkdir()
        (group / "cgroup.events").write_text(
            "populated 1\n" if condition != "bad_kernel_data" else "frozen 0\n"
        )
    with pytest.raises(CapabilityUnavailableError):
        recover(rig, stopped=True)
    assert rig.ledger.active(rig.workspace)[0]["generation"] == lease.generation
    assert not rig.written and not rig.receipts.exists()


@pytest.mark.parametrize("scope", ["remote_effect", "foreign_principal", "foreign_workspace"])
def test_other_operations_and_owners_stay_held(rig, scope):
    workspace = uuid4() if scope == "foreign_workspace" else rig.workspace
    if workspace != rig.workspace:
        rig.ledger.pin_image(workspace, **rig.pin)
    principal = uuid4() if scope == "foreign_principal" else rig.principal
    operation = "remote.dispatch" if scope == "remote_effect" else "xpra.apps"
    lease = rig.ledger.claim(request(rig, operation, workspace=workspace, principal=principal))
    rig.ledger.finish(lease, result_sha256="d" * 64, uncertain=True)
    assert recover(rig, stopped=True) == ()
    assert rig.ledger.active(workspace)[0]["generation"] == lease.generation


def test_recovery_cas_rejects_changed_state_token_and_expiry(rig):
    lease = rig.ledger.claim(request(rig), ttl_seconds=55, xpra_boot_id=rig.boot)
    [original] = rig.ledger.held_xpra_leases(rig.workspace, rig.principal)
    with pytest.raises(StateMismatchError):
        rig.ledger.reconcile_stopped_xpra(
            replace(original, lease=replace(lease, token="wrong")), evidence_sha256="d" * 64
        )
    rig.ledger.renew(lease, ttl_seconds=100)
    with pytest.raises(StateMismatchError):
        rig.ledger.reconcile_stopped_xpra(original, evidence_sha256="d" * 64)
    [current] = rig.ledger.held_xpra_leases(rig.workspace, rig.principal)
    rig.ledger.finish(lease, result_sha256="c" * 64, uncertain=True)
    with pytest.raises(StateMismatchError):
        rig.ledger.reconcile_stopped_xpra(current, evidence_sha256="d" * 64)
    assert rig.ledger.active(rig.workspace)[0]["state"] == "indeterminate"


def test_failed_receipt_write_cannot_release_lease(rig, monkeypatch):
    rig.ledger.claim(request(rig))

    def cannot_write(_directory: Path, _generation: int, _data: bytes) -> str:
        raise OSError("fixture disk full")

    monkeypatch.setattr(recovery, "_retain_receipt", cannot_write)
    with pytest.raises(OSError, match="disk full"):
        recover(rig, stopped=True)
    assert rig.ledger.active(rig.workspace)[0]["state"] == "active"


@pytest.mark.skipif(os.name != "posix", reason="Linux runtime lock and finalization")
def test_managed_finalization_recovers_before_repin_and_refuses_a_live_owner(rig, monkeypatch):
    import fcntl

    from potbot import wsl_core_runtime as core

    if os.getuid() == 0:
        pytest.skip("Run the installation-boundary fixture unprivileged")
    lease = rig.ledger.claim(request(rig), ttl_seconds=300)
    private = rig.private
    private.chmod(0o700)
    core_lock = core._core_runtime_lock
    path = private / "runtime.lock"
    monkeypatch.setattr(core, "_core_runtime_lock", lambda: core_lock(path))
    monkeypatch.setattr(
        core, "_monitor_environment", lambda: {"POTBOT_OPERATOR_CGROUP_ROOT": str(rig.cgroups)}
    )
    args = SimpleNamespace(
        workspace_id=str(rig.workspace),
        principal_id=str(rig.principal),
        schema="potbot",
        home=rig.home,
        private=private,
        rootfs=rig.image,
        qualification_sha256="e" * 64,
        image_digest=rig.pin["digest"],
        image_source=rig.pin["build_commit"],
        xpra_binary="/usr/bin/xpra",
        xpra_sha256="f" * 64,
        model_staging=rig.home,
        shared_models=rig.home,
        shared_tools=rig.home,
        ai_config=rig.home,
        ai_past=rig.home,
        cold_xpra_recovery=True,
    )
    with path.open("wb") as owner:
        path.chmod(0o600)
        fcntl.flock(owner.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(CapabilityUnavailableError, match="already running"):
            core._finalize(args)
        assert not rig.receipts.exists()
    assert core._finalize(args) == 0
    assert rig.ledger.active(rig.workspace) == []
    pin = rig.ledger.image_status(rig.workspace)
    assert pin is not None and pin["revision"] == 2
    [receipt] = rig.receipts.glob(f"lease-{lease.generation}-*.json")
    assert json.loads(receipt.read_bytes())["previous_state"] == "active"
