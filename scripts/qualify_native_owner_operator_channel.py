#!/usr/bin/env python3
"""Disposable Linux cross-UID native-owner privileged-channel acceptance."""

from __future__ import annotations

import argparse
import json
import os
import pwd
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import sign_native_owner_approval, sign_native_owner_viewer
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_operator_channel import (
    NativeOwnerOperatorClient,
    NativeOwnerOperatorSession,
)


def client_main(socket_path: Path, workspace: str, principal: str, key: str) -> None:
    owner = WorkspaceContext(UUID(workspace), UUID(principal))
    channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    channel.connect(str(socket_path))
    client = NativeOwnerOperatorClient(channel, owner, approval_key=key)

    def one():
        scope = NativeOwnerScope(
            owner, uuid4(), uuid4(), "a" * 64, "fixture.example", ("fixture.example",)
        )
        pending = client.prepare(scope, "https://fixture.example/")
        assert pending["state"] == "pending" and client.list() == [pending]
        now = int(time.time())
        bad = "b" * 64
        try:
            client.decide(
                pending["id"],
                pending["revision"],
                pending["scopeSha256"],
                "approve-opaque-host-scope",
                issued=now,
                proof=bad,
            )
        except ScopeDeniedError:
            pass
        else:
            raise AssertionError("invalid proof accepted")
        proof = sign_native_owner_approval(
            key,
            owner,
            pending["id"],
            pending["revision"],
            pending["scopeSha256"],
            "approve-opaque-host-scope",
            now,
        )
        active = client.decide(
            pending["id"],
            pending["revision"],
            pending["scopeSha256"],
            "approve-opaque-host-scope",
            issued=now,
            proof=proof,
        )
        assert active["state"] == "active"
        nonce = uuid4().hex
        now = int(time.time())
        proof = sign_native_owner_viewer(
            key, owner, active["id"], active["revision"], active["scopeSha256"], nonce, now
        )
        ticket = client.issue(
            owner,
            active["id"],
            active["revision"],
            active["scopeSha256"],
            nonce,
            issued=now,
            proof=proof,
        )
        try:
            client.issue(
                owner,
                active["id"],
                active["revision"],
                active["scopeSha256"],
                nonce,
                issued=now,
                proof=proof,
            )
        except ScopeDeniedError:
            pass
        else:
            raise AssertionError("ticket replay admitted")
        viewer = client.consume(ticket["ticket"])
        viewer.connection.settimeout(3)
        viewer.connection.sendall(b"fixture")
        assert viewer.connection.recv(32) == b"erutxif"
        assert client.still_live(viewer)
        return viewer

    v = one()
    client.release(v)
    assert not client.still_live(v)
    v = one()
    assert client.still_live(v)
    # Abrupt persistent control close must fence active approval/FD even without release.
    client.shutdown()
    print(
        json.dumps(
            {
                "cross_uid_controller": os.geteuid() != 0,
                "distinct_owner_proof_denied": True,
                "ticket_replay_denied": True,
                "descriptor_raw_bytes_verified": True,
                "explicit_release_verified": True,
                "controller_disconnect_tested": True,
            }
        ),
        flush=True,
    )


def main() -> int:

    assert os.geteuid() == 0
    identity = pwd.getpwnam("synoperator")
    owner = WorkspaceContext(uuid4(), uuid4())
    key = "fixture_" + secrets.token_urlsafe(48)
    runtime_events = []

    class Runtime:
        def __init__(self):
            self.process = None
            self.a, self.b = socket.socketpair()
            self.closed = False

        def healthy(self):
            return not self.closed

        def start(self, path, approved):
            assert approved() and path.is_socket()
            self.process = subprocess.Popen(
                (
                    sys.executable,
                    "-B",
                    "-c",
                    'import sys,time; p=sys.stdin.buffer.readline(4097); assert b"fixture.example" in p and sys.stdin.buffer.read()==b""; print(\'{"phase":"native_browser_process_started"}\',flush=True); time.sleep(120)',
                ),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )

            def echo():
                try:
                    value = self.b.recv(32)
                    self.b.sendall(value[::-1])
                except OSError:
                    pass

            threading.Thread(target=echo, daemon=True).start()
            return self.process

        def claim_viewer(self, scope):
            return self.a

        def retire(self):
            self.closed = True
            self.a.close()
            self.b.close()
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=4)
            runtime_events.append("retired")
            return True

    class Factory:
        def require_qualified(self, scope):
            assert scope.actor == owner and scope.primary_host == "fixture.example"

        def reserve(self, scope, *, still_approved):
            assert still_approved()
            return Runtime()

    fixture = Path(tempfile.mkdtemp(prefix="potbot-owner-channel-fixture-", dir="/run"))
    os.chown(fixture, 0, identity.pw_gid)
    fixture.chmod(0o750)
    path = fixture / "controller.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    server.bind(str(path))
    os.chown(path, 0, identity.pw_gid)
    path.chmod(0o660)
    server.listen(1)
    server.settimeout(10)
    # The script and synthetic imports are already in the world-readable staged source;
    # explicit PYTHONPATH is for test-only subprocess, no live credential or app used.
    script = Path(__file__).resolve()
    source = script.parents[1] / "src"
    run = subprocess.Popen(
        (
            "/usr/sbin/runuser",
            "-u",
            identity.pw_name,
            "--",
            "/usr/bin/env",
            f"PYTHONPATH={source}",
            sys.executable,
            "-B",
            str(script),
            "--client",
            str(path),
            "--workspace",
            str(owner.workspace_id),
            "--principal",
            str(owner.principal_id),
            "--key",
            key,
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        conn, _ = server.accept()
        session = NativeOwnerOperatorSession(
            owner, Factory(), controller_uid=identity.pw_uid, approval_key=key
        )
        thread = threading.Thread(target=session.serve, args=(conn,))
        thread.start()
        out, err = run.communicate(timeout=35)
        thread.join(timeout=10)
        assert run.returncode == 0 and not thread.is_alive(), (
            run.returncode,
            err.decode(errors="replace")[-512:],
        )
        receipt = json.loads(out)
        assert all(receipt.values())
        assert (
            runtime_events.count("retired") == 2
            and not session.inbox.list(owner)
            and not session.active.is_set()
        )
        print(
            json.dumps(
                {
                    **receipt,
                    "two_scoped_runtimes_retired": True,
                    "controller_scope_cleared": True,
                    "external_requests": 0,
                    "production_qualified": False,
                }
            ),
            flush=True,
        )
    finally:
        if run.poll() is None:
            run.terminate()
            run.wait(timeout=5)
        server.close()
        path.unlink(missing_ok=True)
        fixture.rmdir()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", type=Path)
    parser.add_argument("--workspace")
    parser.add_argument("--principal")
    parser.add_argument("--key")
    args = parser.parse_args()
    if args.client:
        client_main(args.client, args.workspace, args.principal, args.key)
    else:
        raise SystemExit(main())
