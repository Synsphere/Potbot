"""Actual base-OS systemd execution on disposable CI resources, no Syn claim."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.domain.errors import BudgetUnavailableError, RevisionConflictError, ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.tools.native_workspace_executor import NativeOperation, SystemdNativeExecutor
from potbot.tools.remote_effect_journal import EffectJournal
from potbot.tools.remote_workspace_runner import GrantReplica
from tests.test_remote_execution import remote_effect as remote_effect

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("POTBOT_NATIVE_REMOTE_CI") != "1",
    reason="Requires an explicit disposable Root/systemd CI host",
)


@pytest.fixture
def native(remote_effect, request):
    assert os.getuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
    authority, grant, selected, _now = remote_effect
    root = Path("/var/lib/potbot-remote-ci-" + uuid4().hex[:8])
    root.mkdir(mode=0o755)
    project = root / "workspace"
    project.mkdir(mode=0o700)
    account = "potbot-w-" + authority.workspace_id.hex[:16]
    resources = {}

    def cleanup():
        executor = resources.get("executor")
        if executor is not None:
            for effect in executor.journal.active():
                executor.cancel(effect["effectId"], reason="disposable_fixture_cleanup")
        user = resources.get("user")
        if user is not None:
            assert (
                subprocess.run(
                    ["/usr/bin/pgrep", "-u", str(user.pw_uid)], capture_output=True
                ).returncode
                == 1
            )
            subprocess.run(["/usr/sbin/userdel", account], check=True)
        assert root.parent == Path("/var/lib") and root.name.startswith("potbot-remote-ci-")
        shutil.rmtree(root)

    request.addfinalizer(cleanup)
    subprocess.run(
        [
            "/usr/sbin/useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            str(project),
            "--shell",
            "/usr/sbin/nologin",
            account,
        ],
        check=True,
    )
    import pwd

    user = pwd.getpwnam(account)
    resources["user"] = user
    os.chown(project, user.pw_uid, user.pw_gid)
    journal = EffectJournal(root / "spool")
    executable = Path("/usr/bin/python3").resolve(strict=True)
    code = """import json, os, pathlib, subprocess, sys
work=json.load(sys.stdin)
counter=pathlib.Path('counter')
counter.write_text(str(int(counter.read_text())+1) if counter.exists() else '1')
if work.get('sleep'):
    child=subprocess.Popen(['/usr/bin/sleep','120'])
    pathlib.Path('child').write_text(str(child.pid))
    child.wait()
json.dump({'type_ref':'syn://type/native-ci-result-v1','value':{'uid':os.getuid(),'pid':os.getpid(),'input':work}},sys.stdout)
"""
    script = root / "fixture-worker.py"
    script.write_text(code)
    script.chmod(0o444)
    operation = NativeOperation(
        selected["operationId"],
        selected["installationSha256"],
        selected["environmentSha256"],
        "tool.execute",
        (str(executable), "-I", "-B", str(script)),
        hashlib.sha256(executable.read_bytes()).hexdigest(),
        120,
        64 * 1024**2,
        100,
    )
    from scripts.ci_remote_assignment import assigned_target

    assignment = assigned_target(
        project,
        user,
        authority.workspace_id,
        authority.node_id,
        authority.source_workspace_id,
        authority.source_node_id,
        selected["environmentSha256"],
    )
    control = assignment.__enter__()
    request.addfinalizer(lambda: assignment.__exit__(None, None, None))
    executor = SystemdNativeExecutor(
        journal,
        control=control,
        workspace_id=authority.workspace_id,
        project_root=project,
        account=account,
        uid=user.pw_uid,
        gid=user.pw_gid,
        operations=(operation,),
        memory_capacity_bytes=64 * 1024**2,
        max_concurrent=1,
    )
    resources["executor"] = executor
    yield executor, selected, project, user, authority, grant


def wait_for(predicate, *, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("Native fixture did not reach its expected bounded state")


def test_actual_workspace_uid_result_duplicate_and_controller_restart(native):
    executor, selected, project, user, _authority, _grant = native
    first = executor.admit(selected)
    assert first["state"] == "running"
    finished = wait_for(
        lambda: (
            value
            if (value := executor.reconcile(selected["effectId"]))["state"] == "succeeded"
            else None
        )
    )
    raw = executor.journal.directory / uuid_hex(selected["effectId"]) / "output.json"
    value = json.loads(raw.read_bytes())
    assert value["value"]["uid"] == user.pw_uid and user.pw_uid != 0
    assert finished["outcome"]["outputSha256"] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert executor.admit(selected) == finished
    reopened = EffectJournal(executor.journal.directory)
    assert reopened.read(selected["effectId"]) == finished
    assert project.joinpath("counter").read_text() == "1"


def uuid_hex(value):
    from uuid import UUID

    return UUID(value).hex


def test_capacity_refusal_and_partition_cancel_complete_owned_cgroup(native):
    executor, selected, project, _user, _authority, _grant = native
    work = {"sleep": True}
    selected = {**selected, "input": work, "inputSha256": content_hash(work)}
    executor.admit(selected)
    wait_for(lambda: project.joinpath("child").exists())
    second = {**selected, "effectId": str(uuid4()), "jobId": str(uuid4())}
    with pytest.raises(BudgetUnavailableError):
        executor.admit(second)
    with pytest.raises(ScopeDeniedError):
        executor.journal.read(second["effectId"])
    executor.tick(authority_valid=lambda _: False)
    assert executor.journal.read(selected["effectId"])["state"] == "cancelled"
    child = int(project.joinpath("child").read_text())
    wait_for(lambda: not Path("/proc", str(child)).exists())
    assert executor.admit(selected)["state"] == "cancelled"
    assert project.joinpath("counter").read_text() == "1"


def test_intent_without_start_ack_is_unknown_and_never_relaunched(native):
    executor, selected, project, _user, _authority, _grant = native
    executor.journal.intent(selected, boot_id=executor.boot_id)
    observed = executor.admit(selected)
    assert observed["state"] == "outcome_unknown" and not project.joinpath("counter").exists()
    assert executor.admit(selected) == observed
    with pytest.raises(RevisionConflictError):
        executor.journal.intent({**selected, "taskSha256": "af" * 32}, boot_id=executor.boot_id)


def test_target_grant_replica_retains_terminal_revocation(native):
    executor, _selected, _project, _user, authority, grant = native
    replica = GrantReplica(executor.journal, authority, grant.issuer_principal_id)
    assert replica.update(authority.source_syn_sha256, grant.to_dict()) == grant
    revoked = replace(grant, revision=2, revocation_generation=2, revoked=True)
    replica.update(authority.source_syn_sha256, revoked.to_dict())
    with pytest.raises(ScopeDeniedError):
        replica.update(authority.source_syn_sha256, grant.to_dict())
    again = GrantReplica(
        EffectJournal(executor.journal.directory), authority, grant.issuer_principal_id
    )
    assert again.current(str(grant.id)).revoked
    with pytest.raises(ScopeDeniedError):
        again.update(
            "00" * 32, replace(grant, expires_at=datetime.now(UTC) + timedelta(hours=2)).to_dict()
        )


@pytest.fixture
def native_application(native):
    from types import SimpleNamespace

    from potbot.domain.remote_applications import LAUNCH
    from potbot.tools.native_applications import NativeApplications

    executor, selected, project, user, _authority, _grant = native
    executable = Path("/usr/bin/python3").resolve(strict=True)
    script = project.parent / "fixed-application.py"
    script.write_text(
        "import os,pathlib,subprocess\n"
        "p=pathlib.Path('application-count')\n"
        "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
        "child=subprocess.Popen(['/usr/bin/sleep','120'])\n"
        "pathlib.Path('application-child').write_text(str(child.pid))\n"
        "pathlib.Path('application-uid').write_text(str(os.getuid()))\n"
        "child.wait()\n",
        encoding="utf-8",
    )
    script.chmod(0o444)
    operation = NativeOperation(
        "ed" * 32,
        "ac" * 32,
        selected["environmentSha256"],
        "apps.launch",
        (str(executable), "-I", "-B", str(script)),
        hashlib.sha256(executable.read_bytes()).hexdigest(),
        120,
        64 * 1024**2,
        100,
    )
    executor.operations[operation.operation_id] = operation
    epoch = str(uuid4())
    # This fixture qualifies actual UID/systemd/cgroup/recovery, not Xpra.
    display = SimpleNamespace(
        unit_name="basic.target",
        application_environment=lambda value: {
            "DISPLAY": ":701",
            "XAUTHORITY": "/fixture-not-an-X11-qualification",
        },
    )
    apps = NativeApplications(executor, display, max_session_seconds=3600)
    value = {
        "schema": LAUNCH,
        "sessionId": str(uuid4()),
        "operationId": operation.operation_id,
        "installationSha256": operation.installation_sha256,
        "environmentSha256": operation.environment_sha256,
        "guiEpoch": epoch,
        "lease": {
            key: selected[key]
            for key in (
                "sourceWorkspaceId",
                "sourceNodeId",
                "targetWorkspaceId",
                "targetNodeId",
                "principalId",
                "grantId",
                "grantRevision",
                "revocationGeneration",
                "grantSha256",
                "permission",
                "issuedAt",
                "expiresAt",
            )
        },
    }
    value["lease"]["permission"] = "apps.launch"
    yield apps, value, project, user, selected
    for record in apps.journal.active():
        apps.stop(record["sessionId"], reason="disposable_fixture_cleanup")


def test_actual_native_application_recovers_original_pid_and_detach_does_not_stop_it(
    native_application,
):
    from potbot.tools.native_applications import NativeApplications

    apps, value, project, user, _job = native_application
    first = apps.start(value)
    assert first["state"] in {"intent", "running"}
    wait_for(lambda: project.joinpath("application-child").exists())
    observed = wait_for(
        lambda: row if (row := apps.status(value["sessionId"]))["state"] == "running" else None
    )
    assert project.joinpath("application-uid").read_text() == str(user.pw_uid)
    # A viewer detaches independently and submits no application stop. A new
    # controller recovers the original PID from the retained unit and journal.
    reopened = NativeApplications(apps.executor, apps.display, max_session_seconds=3600)
    recovered = reopened.start(value)
    assert recovered["pid"] == observed["pid"] and Path("/proc", str(observed["pid"])).exists()
    assert project.joinpath("application-count").read_text() == "1"
    child = int(project.joinpath("application-child").read_text())
    assert reopened.stop(value["sessionId"])["state"] == "closed"
    wait_for(lambda: not Path("/proc", str(child)).exists())
    assert (
        reopened.start(value)["state"] == "closed"
        and project.joinpath("application-count").read_text() == "1"
    )


def test_actual_application_reservation_competes_with_jobs_and_revocation_retires_descendants(
    native_application,
):
    apps, value, project, _user, job = native_application
    apps.start(value)
    wait_for(lambda: project.joinpath("application-child").exists())
    with pytest.raises(BudgetUnavailableError):
        apps.executor.admit(job)
    child = int(project.joinpath("application-child").read_text())
    apps.tick(authority_valid=lambda _original: False)
    wait_for(lambda: not Path("/proc", str(child)).exists())
    assert apps.status(value["sessionId"])["state"] == "closed"
    # The retired application releases the SAME capacity ledger used by jobs.
    apps.executor.admit(job)
    finished = wait_for(
        lambda: (
            row
            if (row := apps.executor.reconcile(job["effectId"]))["state"] == "succeeded"
            else None
        )
    )
    assert finished["outcome"]["returnCode"] == 0
