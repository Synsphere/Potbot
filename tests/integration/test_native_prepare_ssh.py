"""Actual OpenSSH + signed offline pip + PostgreSQL on an ephemeral CI runner.

The explicit gate prevents creating system accounts on an operator machine.
Packages, SSH keys, server, workspace and owner are disposable test fixtures.
"""

import base64
import getpass
import hashlib
import json
import os
import shlex
import socket
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.controller.remote_provisioning import RemoteProvisioning
from potbot.credentials import CredentialStore
from potbot.domain.remote_provisioning import registration
from potbot.domain.serialization import content_hash
from potbot.persistence.database import admin_connection
from potbot.tools.remote_provisioner import NativeProvisioner
from potbot.tools.remote_release_material import NativeReleaseCache
from potbot.tools.remote_ssh import OpenSSH, RemoteFailure, bind_identity
from potbot.tools.temporary import TemporaryDirectory
from tests.integration.test_live_controls import SETUP
from tests.integration.test_remote_workspaces import _owners
from tests.remote_provisioning_fixtures import (
    MemoryVault,
    inspect_review,
    prepare_review,
    signed_bundle,
)

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        os.environ.get("POTBOT_NATIVE_SSH_ACCEPTANCE") != "1",
        reason="Privileged disposable SSH acceptance has its own required CI job",
    ),
]


def test_real_pinned_ssh_signed_bootstrap_and_lost_ack_recovery(app_env, tmp_path, request):
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_OS") == "Linux"
    import pwd

    with pytest.raises(KeyError):
        pwd.getpwnam("potbot-node")
    _owners(app_env)
    # StrictModes checks ancestors too: authorized keys must not live below /tmp.
    owned_keys = TemporaryDirectory(prefix="potbot-ssh-fixture-", dir=Path.home())
    request.addfinalizer(owned_keys.cleanup)
    fixture = Path(owned_keys.name)
    client_key, host_key = fixture / "client", fixture / "server"
    for key in (client_key, host_key):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, timeout=10
        )
    authorized = fixture / "authorized_keys"
    authorized.write_text(client_key.with_suffix(".pub").read_text())
    authorized.chmod(0o600)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    config = fixture / "sshd_config"
    config.write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {host_key}\n"
        f"AuthorizedKeysFile {authorized}\nPidFile {fixture / 'sshd.pid'}\n"
        f"AllowUsers {getpass.getuser()}\nPasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\nUsePAM yes\nLogLevel VERBOSE\n"
    )
    subprocess.run(["sudo", "-n", "mkdir", "-p", "/run/sshd"], check=True, timeout=5)
    server_log = fixture / "fixture-sshd.log"
    with server_log.open("wb") as diagnostics:
        server = subprocess.Popen(
            ["sudo", "-n", "/usr/sbin/sshd", "-D", "-e", "-f", str(config)],
            stdout=subprocess.DEVNULL,
            stderr=diagnostics,
            start_new_session=True,
        )
    try:
        for _ in range(50):
            assert server.poll() is None
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("The owned disposable SSH server did not start")
        selected = inspect_review(app_env.context)
        node = selected["input"]["node"]
        node_id = str(uuid4())
        key = " ".join(host_key.with_suffix(".pub").read_text().split()[:2])
        fingerprint = "SHA256:" + base64.b64encode(
            hashlib.sha256(base64.b64decode(key.split()[1])).digest()
        ).decode().rstrip("=")
        node.update(
            id=node_id,
            hostname="127.0.0.1",
            port=port,
            username=getpass.getuser(),
            ssh_public_key=key,
            ssh_fingerprint=fingerprint,
            credential_reference=f"secret://remote-nodes/{node_id}/ssh",
        )
        unsafe_parent = "/srv/potbot/workspaces/" + uuid4().hex
        root = unsafe_parent + "/workspace"
        subprocess.run(
            [
                "sudo",
                "-n",
                "install",
                "-d",
                "-o",
                "root",
                "-g",
                "root",
                "-m",
                "0755",
                "/srv/potbot/workspaces",
            ],
            check=True,
            timeout=5,
        )
        subprocess.run(
            [
                "sudo",
                "-n",
                "install",
                "-d",
                "-o",
                "root",
                "-g",
                "root",
                "-m",
                "0777",
                unsafe_parent,
            ],
            check=True,
            timeout=5,
        )
        selected["input"]["project_root"] = root
        store = CredentialStore("disposable-ssh", backend=MemoryVault())
        remote = registration(node)
        bind_identity(store, remote, "file", client_key)
        ssh = OpenSSH(store, fixture / "native-private")
        cache = tmp_path / "signed-material"
        releases = [signed_bundle(cache, name) for name in ("syn", "potbot-runner")]
        operator = NativeProvisioner(
            app_env.admin_dsn,
            app_env.schema,
            app_env.context,
            SETUP,
            ssh,
            NativeReleaseCache(cache),
        )
        operations = RemoteProvisioning(app_env.db)
        # Every retry is another real read-only observation; never synthesize readiness.
        for _ in range(15):
            selected["requestId"] = str(uuid4())
            operations.request(app_env.context, selected, SETUP)
            inspected = operator.process(selected["requestId"])
            if (
                inspected["state"] != "inspected"
                or inspected["receipt"]["observation"]["systemd_running"]
            ):
                break
            time.sleep(2)
        if inspected["state"] != "inspected":
            pytest.fail(
                inspected["reason"] + "\n" + server_log.read_bytes()[:8192].decode(errors="replace")
            )
        if not inspected["receipt"]["observation"]["systemd_running"]:
            diagnostic = (
                "import json,pathlib,subprocess;"
                "r=subprocess.run(['/usr/bin/systemctl','is-system-running'],capture_output=True,timeout=5);"
                "print(json.dumps({'managerDirectory':pathlib.Path('/run/systemd/system').is_dir(),"
                "'state':r.stdout[:256].decode(errors='replace'),'exit':r.returncode}))"
            )
            observed = ssh.execute(
                remote, "/usr/bin/python3 -I -B -c " + shlex.quote(diagnostic), b""
            )
            pytest.fail("Native manager prerequisite unavailable: " + observed.decode())
        accepted = prepare_review(inspected)
        accepted["input"]["releases"] = releases
        from potbot.tools.remote_planning import plan_from_value

        accepted["manifestSha256"] = plan_from_value(accepted["input"])["manifest_sha256"]
        operations.request(app_env.context, accepted, SETUP)
        refused = operator.process(accepted["requestId"])
        assert (
            refused["state"] == "needs_reconciliation"
            and refused["reason"] == "native_directory_parent_not_protected"
        )
        assert not Path(root).exists(), "No directory may be created below an unsafe parent"
        # Only the test's newly created parent is repaired, by its fixture owner.
        subprocess.run(["sudo", "-n", "chmod", "0755", unsafe_parent], check=True, timeout=5)
        reconcile = {
            "requestId": str(uuid4()),
            "action": "reconcile",
            "confirm": True,
            "sourceRequestId": accepted["requestId"],
            "sourceReviewSha256": content_hash(accepted),
        }
        operations.request(app_env.context, reconcile, SETUP)
        checkpoint = operator.process(reconcile["requestId"])
        assert checkpoint["receipt"]["phase"] == "accounts", checkpoint["reason"]
        resume = {
            **reconcile,
            "requestId": str(uuid4()),
            "action": "resume",
            "checkpointSha256": checkpoint["receipt"]["checkpointSha256"],
        }
        operations.request(app_env.context, resume, SETUP)
        actual_prepare = ssh.prepare
        acknowledged = []

        def lose_first_reply(node, packet, *, mutate):
            value = actual_prepare(node, packet, mutate=mutate)
            if mutate and not acknowledged:
                if value.get("ok") is not True:
                    return value
                acknowledged.append(value["receipt"])
                raise RemoteFailure("ssh_reply_lost_fixture", uncertain=True)
            return value

        ssh.prepare = lose_first_reply
        unconfirmed = operator.process(resume["requestId"])
        assert unconfirmed["state"] == "needs_reconciliation", unconfirmed["reason"]
        assert len(acknowledged) == 1, unconfirmed["reason"]
        reconcile = {**reconcile, "requestId": str(uuid4())}
        operations.request(app_env.context, reconcile, SETUP)
        completed = operator.process(reconcile["requestId"])
        assert completed["state"] == "prepared", completed["reason"]
        assert completed["receipt"] == acknowledged[0]
        assert completed["receipt"]["attemptId"] == checkpoint["receipt"]["attemptId"]
        assert (
            not completed["receipt"]["servicesActivated"]
            and not completed["receipt"]["runtimeQualified"]
        )
        assert not any(completed["receipt"]["capabilityReadiness"].values())
        with admin_connection(app_env.admin_dsn, app_env.schema) as connection:
            assert (
                connection.execute(
                    "SELECT count(*) AS n FROM remote_provisioning_attempts"
                ).fetchone()["n"]
                == 1
            )
            assert (
                connection.execute(
                    "SELECT count(*) AS n FROM native_workspace_deployments"
                ).fetchone()["n"]
                == 0
            )
        subprocess.run(
            [
                "sudo",
                "-n",
                "/usr/bin/python3",
                "-I",
                "-B",
                "-c",
                "import pathlib,sys;p=pathlib.Path(sys.argv[1]);assert (p/'models').is_dir();assert (p/'.gitignore').read_text().splitlines()==['models/']",
                root,
            ],
            check=True,
            timeout=5,
        )
        # Reconciliation verifies retained resources and installed bytes.
        subprocess.run(["sudo", "-n", "chmod", "0700", root + "/models"], check=True, timeout=5)
        changed = {**reconcile, "requestId": str(uuid4())}
        operations.request(app_env.context, changed, SETUP)
        tampered = operator.process(changed["requestId"])
        assert (
            tampered["state"] != "prepared"
            and tampered["reason"] == "native_models_directory_changed"
        )
        evidence = Path("artifacts/remote-prepare/actual-ssh.json")
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(
            json.dumps(
                {
                    "fixture": "Ephemeral Ubuntu CI host; real SSH/pip/SQL, synthetic packages and all identities",
                    "authenticatedSSH": True,
                    "lostAcknowledgementReconciled": True,
                    "unsafeParentRejectedBeforeDirectoryCreation": True,
                    "sameCheckpointResumed": True,
                    "sameAttempt": completed["receipt"]["attemptId"]
                    == acknowledged[0]["attemptId"],
                    "changedResourceRejected": True,
                    "receipt": completed["receipt"],
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        if server.poll() is None:
            subprocess.run(
                ["sudo", "-n", "kill", "-TERM", "--", "-" + str(server.pid)], check=True, timeout=5
            )
        server.wait(timeout=10)
