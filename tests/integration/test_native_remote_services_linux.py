"""Actual systemd/UID/private-bus lifecycle with synthetic service programs.

This proves service installation and fencing, never real Syn enrollment or RPC.
The genuine native Syn transport has its own independent acceptance workflow.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.tools import native_remote_services as services

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("POTBOT_NATIVE_REMOTE_CI") != "1",
    reason="Requires an explicit disposable Root/systemd CI host",
)


def wait_for(predicate):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.05)
    raise AssertionError("Owned fixture service did not reach its expected bounded state")


@pytest.fixture
def installation(request):
    import pwd

    assert os.getuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
    suffix = uuid4().hex[:8]
    root = Path("/var/lib/potbot-nr-service-ci-" + suffix)
    root.mkdir(mode=0o755)
    account = "potbot-nr-ci-" + suffix
    resources = {}

    def cleanup():
        value = resources.get("value")
        if value:
            subprocess.run(["/usr/bin/systemctl", "stop", *services.units(value)], check=False)
            for name in services.units(value):
                candidate = services.UNITS / name
                if candidate.exists() and not candidate.is_symlink():
                    candidate.unlink()
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True)
            subprocess.run(
                ["/usr/bin/systemctl", "reset-failed", *services.units(value)], check=False
            )
        user = resources.get("user")
        if user:
            assert (
                subprocess.run(
                    ["/usr/bin/pgrep", "-u", str(user.pw_uid)], capture_output=True
                ).returncode
                == 1
            )
            subprocess.run(["/usr/sbin/userdel", account], check=True)
        assert root.parent == Path("/var/lib") and root.name.startswith("potbot-nr-service-ci-")
        shutil.rmtree(root)

    request.addfinalizer(cleanup)
    subprocess.run(
        [
            "/usr/sbin/useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            str(root),
            "--shell",
            "/usr/sbin/nologin",
            account,
        ],
        check=True,
    )
    user = pwd.getpwnam(account)
    resources["user"] = user
    identity = root / "identity"
    identity.mkdir(mode=0o700)
    os.chown(identity, user.pw_uid, user.pw_gid)
    node, workspace = str(uuid4()), str(uuid4())
    (root / "identity.native-host.json").write_bytes(
        services.canonical(
            {
                "profile": "syn.native-host-policy/1",
                "workspace_id": workspace,
                "node_id": node,
                "expected_operator": "12" * 32,
                "execution_profile": "base_os",
                "role": "workspace-controller",
                "owner_uid": user.pw_uid,
            }
        )
    )
    (root / "relay.json").write_text("{}")
    (root / "runner.json").write_bytes(
        services.canonical(
            {
                "profile": "potbot.native-remote-target/1",
                "workspace_id": workspace,
                "node_id": node,
                "environment_sha256": "34" * 32,
            }
        )
    )
    # An interpreter-shaped fixture dispatches no Syn crypto. Each long-lived
    # process retains actual Linux UID and its real systemd dependency/cgroup.
    program = root / "fixture-python"
    program.write_text("""#!/usr/bin/python3
import json, os, pathlib, signal, sys, time
root=pathlib.Path(__file__).parent
if 'write-scope' in sys.argv:
    assert os.getuid()==0
    (root/'scope-written').write_text('root')
    raise SystemExit(0)
if 'syn.native_host.relay' in sys.argv:
    assert (root/'identity/agent.json').read_text()=='fixture only'
if 'custody' in sys.argv:
    directory=pathlib.Path(os.environ['XDG_DATA_HOME'])
    (directory/'custody-uid').write_text(str(os.getuid()))
    assert os.path.exists(os.environ['DBUS_SESSION_BUS_ADDRESS'].removeprefix('unix:path='))
while True:
    time.sleep(.1)
""")
    program.chmod(0o755)
    value = services.parse(
        {
            "profile": services.PROFILE,
            "node_id": node,
            "workspace_id": workspace,
            "prepare_receipt_sha256": "56" * 32,
            "manifest_sha256": "78" * 32,
            "environment_sha256": "34" * 32,
            "account": account,
            "uid": user.pw_uid,
            "gid": user.pw_gid,
            "home": str(root),
            "identity_root": str(identity),
            "credential_data_root": str(root / "credentials"),
            "syn_python": str(program),
            "runner_python": str(program),
            "relay_config": str(root / "relay.json"),
            "runner_profile": str(root / "runner.json"),
        }
    )
    resources["value"] = value
    return value, root, user


def pid(unit):
    return int(services.systemctl("show", unit, "--property=MainPID", "--value").strip())


def test_real_private_bus_starts_locked_and_reuses_installed_units_without_new_identity(
    installation,
):
    value, root, user = installation
    services.install(value)
    originals = {name: (services.UNITS / name).stat().st_ino for name in services.units(value)}
    services.install(value)
    assert originals == {name: (services.UNITS / name).stat().st_ino for name in originals}
    result = services.activate(value)
    assert result == {
        "state": "enrollment_required",
        "identitiesCreated": False,
        "keystoreUnlocked": False,
    }
    assert not (root / "identity/agent.json").exists()
    assert wait_for(lambda: (root / "credentials/custody-uid").exists())
    assert (root / "credentials/custody-uid").read_text() == str(user.pw_uid)
    assert (root / "scope-written").read_text() == "root"
    names = list(services.units(value))
    assert all(pid(unit) > 0 for unit in names[:2]) and all(pid(unit) == 0 for unit in names[2:])
    original_custody = pid(names[1])
    # Stand-in configuration is explicitly synthetic. A real retained config
    # can only be produced by Syn's private enrollment and adoption commands.
    (root / "identity/agent.json").write_text("fixture only")
    assert services.activate(value)["state"] == "services_started"
    assert pid(names[1]) == original_custody
    for name, uid in zip(names, [user.pw_uid, user.pw_uid, user.pw_uid, 0, 0], strict=True):
        process = wait_for(lambda unit=name: pid(unit))
        actual = next(
            row
            for row in Path(f"/proc/{process}/status").read_text().splitlines()
            if row.startswith("Uid:")
        )
        assert list(map(int, actual.split()[1:])) == [uid] * 4
    services.systemctl("stop", names[1])
    wait_for(lambda: all(pid(name) == 0 for name in names[1:]))
    assert (root / "identity/agent.json").read_text() == "fixture only"


def test_conflicting_unit_and_writable_policy_are_refused_before_activation(installation):
    value, root, _user = installation
    services.install(value)
    first = services.UNITS / next(iter(services.units(value)))
    first.write_bytes(first.read_bytes() + b"# conflicting fixture change\n")
    with pytest.raises(ValueError, match="conflict"):
        services.install(value)
    assert all(pid(name) == 0 for name in services.units(value))
    policy = root / "identity.native-host.json"
    policy.chmod(0o666)
    with pytest.raises(ValueError, match="protected"):
        services.activate(value)
    assert all(pid(name) == 0 for name in services.units(value))
