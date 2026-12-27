"""Linux-specific context placeholder recovery regression tests."""

import os
import time
from pathlib import Path
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="requires Linux descriptor-relative metadata"
)


def fixture(tmp_path, monkeypatch, *, writable=False):
    from potbot.context import placeholder_recovery as recovery
    from potbot.tools.agent_homes import AgentHomeRegistry
    from potbot.tools.workspace_concurrency import (
        AccessRequest,
        AccessResource,
        WorkspaceLeaseLedger,
    )

    workspace, agent = uuid4(), uuid4()
    home = tmp_path / "home"
    home.mkdir()
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    private = tmp_path / "private"
    private.mkdir()
    ledger = WorkspaceLeaseLedger(private / "leases.sqlite", workspace_home=home)
    ledger.pin_image(
        workspace,
        digest="a" * 64,
        image_ref="ghcr.io/synsphere/potbot-sandbox@sha256:" + "a" * 64,
        build_commit="b" * 40,
        platform="linux/amd64",
        rootfs_path=rootfs,
        qualification_sha256="c" * 64,
    )
    AgentHomeRegistry(ledger, workspace_name="fixture")
    directory = agent.hex
    with ledger._connect() as db:
        db.execute(
            "INSERT INTO agent_homes VALUES(?,?,?,?,?,69)",
            (str(workspace), str(agent), directory, 1, 1000),
        )
    target = home / directory
    target.mkdir()
    for name in ("AGENTS.md", "MODEL.md", "MEMORY.md"):
        path = target / name
        path.touch()
        path.chmod(0o644 if writable and name == "MEMORY.md" else 0o444)
    req = AccessRequest(
        workspace,
        agent,
        "agent.context.placeholders",
        uuid4().hex,
        "unknown",
        (AccessResource("workspace", "*", "write"),),
        "a" * 64,
    )
    lease = ledger.claim(req, replay_existing=False)
    with ledger._connect() as db:
        db.execute(
            "UPDATE leases SET expires_ns=? WHERE lease_id=?",
            (time.time_ns() - 10_000_000, lease.lease_id),
        )
    monkeypatch.setattr(recovery, "require_quiet_worker_scopes", lambda _: 0)
    return recovery, ledger, workspace, agent, lease


def test_cold_placeholders_exact_completed_postcondition(tmp_path, monkeypatch):
    recovery, ledger, workspace, agent, lease = fixture(tmp_path, monkeypatch)
    assert (
        recovery.recover_stopped_context_placeholders(
            ledger, workspace, worker_cgroups=Path("/unused"), distro_was_stopped=False
        )
        == ()
    )
    with ledger._connect() as db:
        assert (
            db.execute(
                "SELECT state FROM leases WHERE generation=?", (lease.generation,)
            ).fetchone()[0]
            == "active"
        )
    assert recovery.recover_stopped_context_placeholders(
        ledger, workspace, worker_cgroups=Path("/unused"), distro_was_stopped=True
    ) == (lease.generation,)
    with ledger._connect() as db:
        assert (
            db.execute(
                "SELECT state FROM leases WHERE generation=?", (lease.generation,)
            ).fetchone()[0]
            == "reconciled"
        )
    reports = list((ledger.path.parent / "context-placeholder-recovery").glob("*.json"))
    assert len(reports) == 1 and reports[0].stat().st_mode & 0o777 == 0o600


def test_cold_placeholders_writable_file_retains_fence(tmp_path, monkeypatch):
    from potbot.domain.errors import ScopeDeniedError

    recovery, ledger, workspace, agent, lease = fixture(tmp_path, monkeypatch, writable=True)
    with pytest.raises(ScopeDeniedError):
        recovery.recover_stopped_context_placeholders(
            ledger, workspace, worker_cgroups=Path("/unused"), distro_was_stopped=True
        )
    with ledger._connect() as db:
        assert (
            db.execute(
                "SELECT state FROM leases WHERE generation=?", (lease.generation,)
            ).fetchone()[0]
            == "active"
        )
    assert not (ledger.path.parent / "context-placeholder-recovery").exists()
