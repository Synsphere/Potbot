"""Disposable real managed-root startup; no website or account access."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import select
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.tools import managed_native_owner_broker as broker
from potbot.tools.browser_approval_proof import sign_native_owner_preparation
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorClient
from potbot.tools.temporary import TemporaryDirectory
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

IMAGE = "51fa6af0ca90adf27c18bf571ef71cfab059d83fabc411e4ef90eff510fb2108"
JOIN = "3474b6812a9db4b76fcf70c02d822f2b98e792fe66defecab5ed8c2ad7e8fb19"
XPRA = "9ad9efcd5d4ea37d4a9282d2677eb6221e95ec34c87f455acdd5e3769cdbe89b"


def child_client(workspace, principal, endpoint):
    owner = WorkspaceContext(UUID(workspace), UUID(principal))
    key = sys.stdin.readline(130).strip()
    with_client = NativeOwnerOperatorClient.connect(endpoint, owner, approval_key=key)
    try:
        assert os.geteuid() != 0 and with_client.list() == []
        scope = NativeOwnerScope(
            owner, uuid4(), uuid4(), "a" * 64, "fixture.example", ("fixture.example",)
        )
        command = {
            "confirm": True,
            "workspaceId": workspace,
            "principalId": principal,
            "sessionId": scope.session.hex,
            "accountId": str(scope.account),
            "taskSha256": scope.task_sha256,
            "primaryHost": scope.primary_host,
            "hosts": list(scope.hosts),
            "url": "https://fixture.example/",
        }
        issued = int(time.time())
        proof = sign_native_owner_preparation(key, owner, command, issued)
        pending = with_client.prepare(scope, command["url"], issued=issued, proof=proof)
        assert pending["state"] == "pending"
        print("FIXTURE_UNPRIVILEGED_PENDING", flush=True)
        deadline = time.monotonic() + 15
        while with_client.healthy() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not with_client.healthy(), "managed parent loss did not fence the controller"
        print("FIXTURE_UNPRIVILEGED_FENCED", flush=True)
    finally:
        with_client.shutdown()


def _read_line(stream, timeout):
    assert select.select([stream], [], [], timeout)[0], "fixture readiness deadline"
    return stream.readline().strip()


def main(candidate, rootfs):
    assert os.geteuid() == 0
    # Root-only fixture policy root (not /etc/potbot or the live ledger).
    # The runtime and cgroup use unique synthetic workspace UUIDs.
    ident = pwd.getpwnam("synoperator")
    with TemporaryDirectory(prefix="potbot-managed-native-fixture-", dir="/run") as raw_root:
        policy_root = Path(raw_root)
        policy_root.chmod(0o700)
        old = broker.POLICY_ROOT
        broker.POLICY_ROOT = policy_root
        try:
            for with_controller in (False, True):
                workspace, principal = uuid4(), uuid4()
                policy, run_root, endpoint, key, cgroup = broker.managed_paths(workspace)
                policy.parent.mkdir(mode=0o700)
                home = Path("/run") / ("potbot-managed-native-home-" + workspace.hex)
                home.mkdir(mode=0o700)
                qual = policy.parent / "qualification.json"
                qual.write_bytes(candidate.read_bytes())
                qual.chmod(0o600)
                qsha = hashlib.sha256(qual.read_bytes()).hexdigest()
                db = policy.parent / "ledger.sqlite"
                ledger = WorkspaceLeaseLedger(db, workspace_home=home)
                ledger.pin_image(
                    workspace,
                    digest=IMAGE,
                    image_ref="ghcr.io/synsphere/potbot-sandbox@sha256:" + IMAGE,
                    build_commit="e6116db458402e144107a5582bad24606b8dfcb5",
                    platform="linux/amd64",
                    rootfs_path=rootfs,
                    qualification_sha256=qsha,
                )
                obj = {
                    "workspaceId": str(workspace),
                    "principalId": str(principal),
                    "controllerUid": ident.pw_uid,
                    "controllerGid": ident.pw_gid,
                    "approvalKeyFile": str(key),
                    "socket": str(endpoint),
                    "ledger": str(db),
                    "runtime": {
                        "imageDigest": IMAGE,
                        "qualificationSha256": qsha,
                        "rootfs": str(rootfs),
                        "home": str(home),
                    },
                    "displayRoot": str(run_root / "private" / "display"),
                    "cgroupRoot": str(cgroup / "potbot-native-owner"),
                    "qualification": str(qual),
                    "qualificationSha256": qsha,
                    "joinSha256": JOIN,
                    "xpraSha256": XPRA,
                }
                policy.write_text(json.dumps(obj), encoding="utf8")
                policy.chmod(0o600)
                source = Path(__file__).resolve().parents[1] / "src"
                bootstrap = (
                    "import sys;sys.path.insert(0,sys.argv.pop(1));from pathlib import Path;"
                    "from uuid import UUID;from potbot.tools import managed_native_owner_broker as b;"
                    "b.POLICY_ROOT=Path(sys.argv[1]);raise SystemExit(b.run(UUID(sys.argv[2]),UUID(sys.argv[3])))"
                )
                proc = subprocess.Popen(
                    (
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        bootstrap,
                        str(source),
                        str(policy_root),
                        str(workspace),
                        str(principal),
                    ),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                ctl = None
                fixture_key = "f" * 48
                try:
                    proc.stdin.write(fixture_key.encode() + b"\n")
                    proc.stdin.flush()
                    ready = _read_line(proc.stdout, 15)
                    if ready != b"POTBOT_NATIVE_OWNER_BROKER_READY":
                        code = proc.wait(timeout=5)
                        raise AssertionError(
                            (code, ready, proc.stderr.read().decode(errors="replace")[-1000:])
                        )
                    assert (
                        endpoint.is_socket()
                        and key.stat().st_uid == 0
                        and key.stat().st_mode & 0o777 == 0o600
                    )
                    if with_controller:
                        ctl = subprocess.Popen(
                            (
                                "/usr/sbin/runuser",
                                "-u",
                                ident.pw_name,
                                "--",
                                "/usr/bin/env",
                                f"PYTHONPATH={source}",
                                sys.executable,
                                "-B",
                                str(Path(__file__).resolve()),
                                "--client",
                                "--workspace",
                                str(workspace),
                                "--principal",
                                str(principal),
                                "--endpoint",
                                str(endpoint),
                            ),
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                        )
                        ctl.stdin.write(fixture_key.encode() + b"\n")
                        ctl.stdin.flush()
                        assert _read_line(ctl.stdout, 10) == b"FIXTURE_UNPRIVILEGED_PENDING"
                    proc.stdin.close()
                    if ctl is not None:
                        assert _read_line(ctl.stdout, 15) == b"FIXTURE_UNPRIVILEGED_FENCED"
                        ctl.stdin.close()
                        assert ctl.wait(timeout=10) == 0
                    code = proc.wait(timeout=20)
                    assert code == 0, (code, proc.stderr.read().decode(errors="replace")[-600:])
                    assert (
                        not run_root.exists()
                        and not cgroup.exists()
                        and not key.exists()
                        and not endpoint.exists()
                    )
                finally:
                    if ctl is not None and ctl.poll() is None:
                        ctl.terminate()
                        ctl.wait(timeout=5)
                    if proc.poll() is None:
                        proc.stdin.close()
                        proc.wait(timeout=25)
                    home.rmdir()
        finally:
            broker.POLICY_ROOT = old
    print(
        json.dumps(
            {
                "fixture_only": True,
                "production_qualified": False,
                "actual_managed_root_bootstrap": True,
                "actual_qualified_factory_preflight": True,
                "key_parent_pipe_only": True,
                "private_key_removed": True,
                "pending_scope_cross_uid": True,
                "parent_eof_before_controller": True,
                "parent_eof_fenced_controller": True,
                "both_generation_directories_retired": True,
                "external_requests": 0,
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--rootfs", type=Path)
    parser.add_argument("--client", action="store_true")
    parser.add_argument("--workspace")
    parser.add_argument("--principal")
    parser.add_argument("--endpoint", type=Path)
    a = parser.parse_args()
    if a.client:
        child_client(a.workspace, a.principal, a.endpoint)
    else:
        main(a.candidate, a.rootfs)
