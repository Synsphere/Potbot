"""Application recovery/capacity using actual SQLite and a synthetic OS manager."""

import copy
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import (
    BudgetUnavailableError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.remote_applications import LAUNCH
from potbot.tools.native_application_journal import ApplicationJournal
from potbot.tools.native_applications import NativeApplications


class SqliteEffects:
    """In-memory fixture only; this does not qualify Root file custody."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE allocations(effect_id TEXT PRIMARY KEY,memory_bytes INTEGER,boot_id TEXT)"
        )

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def release_resources(self, identifier):
        self.db.execute("DELETE FROM allocations WHERE effect_id=?", (identifier,))


@pytest.fixture
def application(monkeypatch):
    from potbot.tools import native_applications

    monkeypatch.setattr(native_applications, "checked_executable", lambda operation: None)
    monkeypatch.setattr(native_applications, "empty_cgroup", lambda unit, name, kind: None)
    effects = SqliteEffects()
    operation = SimpleNamespace(
        permission="apps.launch",
        installation_sha256="11" * 32,
        environment_sha256="22" * 32,
        operation_id="33" * 32,
        memory_bytes=64,
        cpu_percent=100,
        max_wall_seconds=120,
        argv=("/installed/fixed-app",),
    )
    executor = SimpleNamespace(
        journal=effects,
        control=SimpleNamespace(require=lambda lease: None),
        boot_id=str(uuid4()),
        operations={operation.operation_id: operation},
        memory_capacity_bytes=100,
        max_concurrent=2,
        uid=1234,
        gid=1234,
        project_root="/fixture/workspace",
    )
    state = {"unit": {"LoadState": "not-found", "ControlGroup": ""}, "launches": 0, "lost": False}

    def command(argv):
        if argv[0].endswith("systemd-run"):
            state["launches"] += 1
            name = next(a.removeprefix("--unit=") for a in argv if a.startswith("--unit="))
            state["unit"] = {
                "LoadState": "loaded",
                "ActiveState": "active",
                "SubState": "running",
                "MainPID": "987",
                "ControlGroup": "/system.slice/" + name,
            }
            if state["lost"]:
                raise OSError("synthetic lost acknowledgement")
        else:
            state["unit"] = {
                **state["unit"],
                "ActiveState": "inactive",
                "SubState": "dead",
                "MainPID": "0",
            }
        return b""

    executor.command = command
    executor._unit = lambda name: state["unit"]
    epoch = str(uuid4())
    display = SimpleNamespace(
        unit_name="synthetic-display.service",
        application_environment=lambda selected: {
            "DISPLAY": ":701",
            "XAUTHORITY": "/fixture/Root-cookie",
        },
    )
    now = datetime.now(UTC)
    lease = {
        "schema": "potbot.remote-control-lease/1",
        "leaseId": str(uuid4()),
        "sourceWorkspaceId": str(uuid4()),
        "sourceNodeId": str(uuid4()),
        "targetWorkspaceId": str(uuid4()),
        "targetNodeId": str(uuid4()),
        "principalId": str(uuid4()),
        "grantId": str(uuid4()),
        "grantRevision": 1,
        "revocationGeneration": 1,
        "grantSha256": "44" * 32,
        "permission": "apps.launch",
        "issuedAt": now.isoformat(),
        "expiresAt": (now + timedelta(seconds=25)).isoformat(),
    }
    value = {
        "schema": LAUNCH,
        "sessionId": str(uuid4()),
        "operationId": operation.operation_id,
        "installationSha256": operation.installation_sha256,
        "environmentSha256": operation.environment_sha256,
        "guiEpoch": epoch,
        "lease": lease,
    }
    supervisor = NativeApplications(executor, display, max_session_seconds=3600)
    yield supervisor, value, state, effects
    effects.db.close()


def test_unprovisioned_application_cannot_reserve_or_launch(application):
    apps, value, state, effects = application

    def deny(lease):
        assert lease == value["lease"]
        raise ScopeDeniedError("Missing dedicated host assignment")

    apps.executor.control.require = deny
    with pytest.raises(ScopeDeniedError, match="dedicated"):
        apps.start(value)
    assert not apps.journal.active() and state["launches"] == 0
    assert not effects.db.execute("SELECT * FROM allocations").fetchall()


def test_lost_start_reply_recovers_original_process_without_resubmission(application):
    apps, value, state, effects = application
    state["lost"] = True
    first = apps.start(value)
    assert first["state"] == "outcome_unknown" and state["launches"] == 1
    renewed = copy.deepcopy(value)
    renewed["lease"].update(leaseId=str(uuid4()), issuedAt=datetime.now(UTC).isoformat())
    assert apps.start(renewed)["state"] == "running"
    reopened = NativeApplications(apps.executor, apps.display, max_session_seconds=3600)
    assert reopened.start(renewed)["pid"] == 987 and state["launches"] == 1
    assert effects.db.execute("SELECT count(*) FROM allocations").fetchone()[0] == 1
    assert json.loads(apps.journal.record(value["sessionId"])["launch"])["lease"] == value["lease"]


def test_changed_launch_identity_is_rejected_and_closed_sessions_never_restart(application):
    apps, value, state, effects = application
    first = apps.start(value)
    altered = {**value, "guiEpoch": str(uuid4())}
    with pytest.raises(RevisionConflictError):
        apps.start(altered)
    stopped = apps.stop(value["sessionId"])
    assert stopped["state"] == "closed" and stopped["pid"] is None
    assert apps.start(value) == stopped and state["launches"] == 1
    assert effects.db.execute("SELECT count(*) FROM allocations").fetchone()[0] == 0
    with pytest.raises(RevisionConflictError):
        apps.journal.transition(
            value["sessionId"],
            expected_sequence=stopped["sequence"],
            state="running",
            reason="resurrection",
        )
    assert first["state"] == "running"


def test_application_and_job_share_capacity_and_refusal_leaves_no_launch_intent(application):
    apps, value, state, effects = application
    effects.db.execute("INSERT INTO allocations VALUES('home-job',64,?)", (apps.executor.boot_id,))
    with pytest.raises(BudgetUnavailableError):
        apps.start(value)
    assert state["launches"] == 0 and not apps.journal.active()
    assert effects.db.execute("SELECT effect_id FROM allocations").fetchone()[0] == "home-job"


def test_reopened_intent_and_new_kernel_never_reconstruct_a_start(application):
    apps, value, state, effects = application
    apps.journal.intent(
        value, boot_id=apps.executor.boot_id, memory_bytes=64, capacity_bytes=100, max_active=2
    )
    reopened = NativeApplications(apps.executor, apps.display, max_session_seconds=3600)
    assert reopened.start(value)["state"] == "outcome_unknown" and state["launches"] == 0
    assert effects.db.execute("SELECT count(*) FROM allocations").fetchone()[0] == 1
    with pytest.raises(StateMismatchError, match="original start"):
        reopened.stop(value["sessionId"])
    with pytest.raises(BudgetUnavailableError):
        reopened.start({**value, "sessionId": str(uuid4())})
    apps.executor.boot_id = str(uuid4())
    terminal = reopened.status(value["sessionId"])
    assert terminal["state"] == "closed" and terminal["reason"] == "target_restarted_no_relaunch"
    assert reopened.start(value) == terminal and state["launches"] == 0
    assert effects.db.execute("SELECT count(*) FROM allocations").fetchone()[0] == 0


def test_public_projection_contains_no_recipe_path_or_control_authority(application):
    apps, value, _state, _effects = application
    result = apps.start(value)
    encoded = json.dumps(result)
    assert "lease" not in encoded and "grant" not in encoded and "/fixture" not in encoded
    assert set(result) == {
        "sessionId",
        "state",
        "sequence",
        "operationId",
        "installationSha256",
        "environmentSha256",
        "guiEpoch",
        "pid",
        "reason",
        "createdAt",
        "updatedAt",
    }
    assert ApplicationJournal.allocation(value["sessionId"]) == "app:" + value["sessionId"]


def test_corrupt_session_unit_cannot_stop_any_other_service(application):
    apps, value, state, effects = application
    apps.start(value)
    effects.db.execute(
        "UPDATE applications SET unit='sshd.service' WHERE session_id=?", (value["sessionId"],)
    )
    with pytest.raises(ScopeDeniedError, match="original identifier"):
        apps.stop(value["sessionId"])
    assert state["unit"]["ActiveState"] == "active"
    assert effects.db.execute("SELECT count(*) FROM allocations").fetchone()[0] == 1
