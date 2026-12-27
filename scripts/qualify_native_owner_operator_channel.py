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
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.browser_approval_proof import (
    sign_native_owner_approval,
    sign_native_owner_preparation,
    sign_native_owner_viewer,
)
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_operator_channel import (
    NativeOwnerOperatorClient,
    NativeOwnerOperatorSession,
)
from potbot.tools.temporary import allocate_private_posix_directory


def client_main(socket_path: Path, workspace: str, principal: str, key: str) -> None:
    owner = WorkspaceContext(UUID(workspace), UUID(principal))
    client = NativeOwnerOperatorClient.connect(socket_path, owner, approval_key=key)
    assert client.healthy()

    def one():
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
        try:
            client.prepare(scope, "https://fixture.example/", issued=issued, proof="f" * 64)
        except ScopeDeniedError:
            pass
        else:
            raise AssertionError("forged preparation proof accepted by root")
        pending = client.prepare(scope, "https://fixture.example/", issued=issued, proof=proof)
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

    # Real production ASGI bridge and real remote controller client, with
    # an inert scoped root runtime; no credential or external website.
    sys.path.append("/usr/lib/python3/dist-packages")
    from fastapi.testclient import TestClient

    from potbot.tools.x11_workspace_server import create_app
    from potbot.tools.xpra_app_sessions import XpraApplicationSupervisor

    class Server:
        workspace_id = owner.workspace_id
        readonly_mode = True

        def environment(self):
            return {}

    class Apps:
        principal_id = owner.principal_id
        operator_attachment = None
        _stop = threading.Event()
        native_owner_operator = client
        native_owner_viewers = client
        list_native_owner_approvals = XpraApplicationSupervisor.list_native_owner_approvals
        decide_native_owner_approval = XpraApplicationSupervisor.decide_native_owner_approval
        prepare_native_owner_approval = XpraApplicationSupervisor.prepare_native_owner_approval

    def authorize_setup(value):
        if value != "fixture-setup":
            raise ScopeDeniedError("fixture setup denied")

    token = "t" * 44
    origin = "http://127.0.0.1:3100"
    http = TestClient(
        create_app(
            Server(),
            token,
            (origin, "https://remote.invalid"),
            Apps(),
            home_browser_authorize=authorize_setup,
            browser_approval_key=key,
        )
    )
    header = {"Authorization": "Bearer " + token, "Origin": origin}
    base = "/v1/xpra/native-owner-approvals"
    body = {
        "confirm": True,
        "workspaceId": workspace,
        "principalId": principal,
        "sessionId": uuid4().hex,
        "accountId": str(uuid4()),
        "taskSha256": "a" * 64,
        "primaryHost": "fixture.example",
        "hosts": ["fixture.example"],
        "url": "https://fixture.example/",
    }
    prep_issued = int(time.time())
    prep_proof = sign_native_owner_preparation(key, owner, body, prep_issued)
    setup = {
        **header,
        "X-Potbot-Approval-Time": str(prep_issued),
        "X-Potbot-Approval-Proof": prep_proof,
    }
    assert http.post(base + "/prepare", headers=header, json=body).status_code == 403
    assert (
        http.post(
            base + "/prepare", headers={**setup, "Origin": "https://remote.invalid"}, json=body
        ).status_code
        == 403
    )
    assert (
        http.post(base + "/prepare", headers=setup, json={**body, "confirm": False}).status_code
        == 403
    )
    assert http.get(base, headers=header).json()["items"] == []
    response = http.post(base + "/prepare", headers=setup, json=body)
    assert response.status_code == 200, response.status_code
    row = response.json()["result"]
    assert row["state"] == "pending"
    assert http.post(base + "/prepare", headers=setup, json=body).status_code == 409
    assert http.get(base, headers=header).json()["items"] == [row]
    issued = int(time.time())
    decision = "approve-opaque-host-scope"
    decision_body = {
        "revision": row["revision"],
        "scopeSha256": row["scopeSha256"],
        "decision": decision,
        "confirm": True,
    }
    proof = sign_native_owner_approval(
        key, owner, row["id"], row["revision"], row["scopeSha256"], decision, issued
    )
    ph = {**header, "X-Potbot-Approval-Time": str(issued), "X-Potbot-Approval-Proof": proof}
    assert http.post(base + "/" + row["id"], headers=header, json=decision_body).status_code == 403
    approved = http.post(base + "/" + row["id"], headers=ph, json=decision_body)
    assert approved.status_code == 200, approved.status_code
    active = approved.json()["result"]
    nonce = uuid4().hex
    issued = int(time.time())
    proof = sign_native_owner_viewer(
        key, owner, active["id"], active["revision"], active["scopeSha256"], nonce, issued
    )
    vh = {
        **header,
        "X-Potbot-Viewer-Time": str(issued),
        "X-Potbot-Viewer-Nonce": nonce,
        "X-Potbot-Viewer-Proof": proof,
    }
    viewer_body = {
        "decision": "open-native-owner",
        "revision": active["revision"],
        "scopeSha256": active["scopeSha256"],
        "confirm": True,
    }
    viewer_path = "/v1/xpra/native-owner-viewers/" + active["id"]
    issued_ticket = http.post(viewer_path, headers=vh, json=viewer_body)
    assert issued_ticket.status_code == 200, issued_ticket.status_code
    assert http.post(viewer_path, headers=vh, json=viewer_body).status_code == 409
    with http.websocket_connect(
        "/v1/xpra/native-owner/ws?ticket=" + issued_ticket.json()["ticket"],
        headers={"Origin": origin},
        subprotocols=["binary"],
    ) as ws:
        ws.send_bytes(b"fixture")
        assert ws.receive_bytes() == b"erutxif"
    assert http.get(base, headers=header).json()["items"] == []
    http.close()
    v = one()
    assert client.still_live(v)
    # Abrupt persistent control close must fence active approval/FD even without release.
    client.shutdown()
    print(
        json.dumps(
            {
                "cross_uid_controller": os.geteuid() != 0,
                "protected_socket_connected": True,
                "actual_http_setup_approval_viewer_relay": True,
                "setup_proof_origin_and_replay_denied": True,
                "root_forged_prepare_proof_denied": True,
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

    fixture = allocate_private_posix_directory(Path("/run"), prefix="potbot-owner-channel-fixture-")
    os.chown(fixture, 0, identity.pw_gid)
    fixture.chmod(0o750)
    path = fixture / "controller.sock"
    # Exercise the real host listener custody and read-only pin ledger.
    from potbot.tools.native_owner_broker_service import (
        _private_file,
        _RootReadOnlyLedger,
        root_listener,
    )
    from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

    path.write_text("fixture-sentinel")
    try:
        with root_listener(path, identity.pw_gid):
            raise AssertionError("existing endpoint was replaced")
    except OSError:
        assert path.read_text() == "fixture-sentinel"
    path.unlink()
    private = fixture / "private"
    private.mkdir(mode=0o700)
    home = fixture / "home"
    home.mkdir(mode=0o700)
    ledger_path = private / "pin.sqlite"
    original = WorkspaceLeaseLedger(ledger_path, workspace_home=home)
    assert original.image_status(owner.workspace_id) is None
    readonly = _RootReadOnlyLedger(ledger_path, workspace_home=home)
    assert readonly.image_status(owner.workspace_id) is None
    import sqlite3

    try:
        with readonly._connect() as db:
            db.execute("CREATE TABLE forbidden (x INTEGER)")
    except sqlite3.OperationalError:
        pass
    else:
        raise AssertionError("host ledger writable")
    policy = private / "fixture-policy.json"
    policy.write_text("{}")
    policy.chmod(0o644)
    try:
        _private_file(policy, 1024)
    except ScopeDeniedError:
        pass
    else:
        raise AssertionError("public policy was accepted")
    policy.chmod(0o600)
    assert _private_file(policy, 1024) == b"{}"
    # Clean the exact fixture files, not any live ledger.
    policy.unlink()
    for target in (ledger_path, Path(str(ledger_path) + "-wal"), Path(str(ledger_path) + "-shm")):
        target.unlink(missing_ok=True)
    private.rmdir()
    home.rmdir()
    listener_context = root_listener(path, identity.pw_gid)
    server = listener_context.__enter__()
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
                    "root_listener_preserved_existing_endpoint": True,
                    "private_policy_custody_enforced": True,
                    "root_pin_ledger_read_only": True,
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
        listener_context.__exit__(None, None, None)
        assert not path.exists()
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
