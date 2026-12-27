"""Synthetic real private Xpra to Potbot Qt relay acceptance, no account or external egress.

Run --serve in the Linux operator fixture, --desktop on the Windows host.
The fixture-only factory creates a disposable GTK target, never a real browser
or a production qualification. Actual inbox, HMAC, ticket, relay and Qt decoder
are exercised. The small fixture service adapter stands in for the BFF only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

ORIGIN = "http://127.0.0.1:3100"
XPRA_SHA = "9ad9efcd5d4ea37d4a9282d2677eb6221e95ec34c87f455acdd5e3769cdbe89b"
JOIN_SHA = "3474b6812a9db4b76fcf70c02d822f2b98e792fe66defecab5ed8c2ad7e8fb19"


def serve(
    port: int,
    token: str,
    signed_rootfs: Path | None = None,
    factory_candidate: Path | None = None,
    broker: bool = False,
) -> int:
    from pathlib import PurePosixPath

    import uvicorn
    from fastapi import FastAPI, Header, HTTPException
    from qualify_native_owner_protocol import _APP

    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.browser_approval_proof import sign_native_owner_viewer
    from potbot.tools.isolation import _seccomp_fd
    from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
    from potbot.tools.native_owner_browser_host import NativeOwnerConnectGateway
    from potbot.tools.native_owner_cgroup import NativeOwnerCgroup, _require_join_pin
    from potbot.tools.native_owner_display import NativeOwnerDisplayLease
    from potbot.tools.native_owner_factory import QualifiedNativeOwnerRuntimeFactory
    from potbot.tools.native_owner_lifecycle import NativeOwnerLifecycle
    from potbot.tools.native_owner_runtime_plan import native_owner_argv, recipe_sha256
    from potbot.tools.native_owner_viewer import NativeOwnerViewerAuthority
    from potbot.tools.native_owner_viewer_routes import register_native_owner_viewer_routes
    from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
    from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

    assert os.geteuid() == 0 and len(token) >= 32
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(
        owner, uuid4(), uuid4(), "a" * 64, "fixture.example", ("fixture.example",)
    )
    root = Path("/run") / ("potbot-native-qt-" + uuid4().hex[:8])
    root.mkdir(mode=0o700)
    events = root / "fixture-events"
    events.touch(mode=0o600)
    parent = Path("/sys/fs/cgroup") / root.name
    parent.mkdir(mode=0o700)
    (parent / "cgroup.subtree_control").write_text("+memory +pids")
    group = parent / "potbot-native-owner"
    group.mkdir(mode=0o700)
    (group / "cgroup.subtree_control").write_text("+memory +pids")
    key = secrets.token_urlsafe(48)
    app_process = None
    lease = None
    retired = False
    gateway_closed = False
    browser_group = None
    browser_dispatch = False
    tls_hellos = 0
    tls_lock = threading.Lock()
    rootfs_verified = False
    renderer_evidence = {}
    actual_factory = None
    factory_pin_sha = None
    if signed_rootfs is not None:
        # Exact previously verified signed fixture image only. No arbitrary guest
        # image, overlays, diagnostic instrumentation or production admission.
        signed_rootfs = signed_rootfs.resolve(strict=True)
        stage = signed_rootfs.parent.parent
        assert str(stage) == "/mnt/potbot-fast-browser-cache/native-owner-qual-51fa6af0"
        expected = {
            "native_owner_browser_worker.py": "8c9bcc44837f4e07e5b86d77e825e98426ffe48ca8e2a273e3672efd01ef693f",
            "potbot/tools/native_owner_browser.py": "a7a9cdbc7361da7327945350074e85e86b52b873d21fb85a60c46e2c157245fd",
            "potbot/tools/connect_policy.py": "2fb7e353528eacfbbe06ef8bdb408d89ba4544e8a69ee34d2f0a60e9be7ee072",
            "potbot/domain/errors.py": "36b942ac6087fa9436586bf2e936ed4a2d49b95ea4cd718170a15f253c0e25a8",
        }
        for n, digest in expected.items():
            f = signed_rootfs / "opt/potbot" / n
            assert (
                f.resolve(strict=True) == f and hashlib.sha256(f.read_bytes()).hexdigest() == digest
            )
        assert (
            hashlib.sha256((stage / "manifest.json").read_bytes()).hexdigest()
            == "51fa6af0ca90adf27c18bf571ef71cfab059d83fabc411e4ef90eff510fb2108"
        )
        assert (
            hashlib.sha256((stage / "signature.json").read_bytes()).hexdigest()
            == "16c3fa84b05d657de9a99ffab58f1593d363a5d96cbe42a03c1e89cd02fe1eb9"
        )
        _require_join_pin(JOIN_SHA)
        rootfs_verified = True
        subprocess.run(
            (
                "/usr/bin/openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=fixture.example",
                "-addext",
                "subjectAltName=DNS:fixture.example",
                "-keyout",
                str(root / "synthetic-key.pem"),
                "-out",
                str(root / "synthetic-cert.pem"),
            ),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(root / "synthetic-cert.pem", root / "synthetic-key.pem")

    class SyntheticTlsGateway(NativeOwnerConnectGateway):
        def __init__(self, grant):
            super().__init__(grant)
            # Test resolver returns an approved public-shaped numeric answer,
            # never performs DNS, and connector NEVER opens an IP socket.
            self.resolver = lambda host, *_args, **_kw: (
                [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        "",
                        ("93.184.216.34", 443),
                    )
                ]
                if host == "fixture.example"
                else []
            )
            self.connect = self.local_connect

        def local_connect(self, addr, *, timeout):
            assert addr == ("93.184.216.34", 443)
            outgoing, peer = socket.socketpair()
            peer.settimeout(5)

            def synthetic_tls():
                nonlocal tls_hellos
                with peer:
                    try:
                        if peer.recv(1, socket.MSG_PEEK) == b"\x16":
                            with tls_lock:
                                tls_hellos += 1
                            with tls.wrap_socket(peer, server_side=True):
                                pass
                    except (OSError, ssl.SSLError):
                        pass  # Intentionally untrusted synthetic certificate; no bypass.

            threading.Thread(target=synthetic_tls, daemon=True).start()
            return outgoing

        def close(self):
            nonlocal gateway_closed
            super().close()
            gateway_closed = True

    class Gateway:
        path = root / "no-network-fixture"
        expired = False

        def start(self):
            pass  # No gateway listener or browser exists in this GTK fixture.

        def close(self):
            nonlocal gateway_closed
            self.expired = True
            gateway_closed = True

    class Runtime:
        def healthy(self):
            return (
                lease is not None
                and lease.healthy()
                and (
                    browser_group is None
                    or app_process is None
                    or browser_group.snapshot().populated
                )
            )

        def start(self, path, approved):
            nonlocal app_process, browser_dispatch
            assert approved()
            if signed_rootfs is not None:
                assert rootfs_verified and browser_group is not None and path.is_socket()
                status = os.open(os.devnull, os.O_WRONLY | os.O_CLOEXEC)
                fd = _seccomp_fd(private_owner_browser_ipc=True, private_owner_chromium_nested=True)
                try:
                    argv = native_owner_argv(
                        PurePosixPath(signed_rootfs),
                        lease.display,
                        PurePosixPath(lease.authority),
                        PurePosixPath(path),
                        fd,
                        status,
                    )
                    leaf = browser_group._claim_join_path()
                    assert approved() and lease.healthy()
                    browser_dispatch = True
                    app_process = subprocess.Popen(
                        ("/usr/local/libexec/potbot-cgroup-join", str(leaf), "--", *argv),
                        cwd="/",
                        env={"LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"},
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        pass_fds=(fd, status),
                    )
                finally:
                    os.close(fd)
                    os.close(status)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if (
                        approved()
                        and lease.healthy()
                        and app_process.poll() is None
                        and browser_group.snapshot().populated
                    ):
                        return app_process
                    time.sleep(0.025)
                raise RuntimeError("Fixture native browser cgroup not admitted")
            assert path == root / "no-network-fixture"
            app_process = subprocess.Popen(
                (
                    "/usr/bin/unshare",
                    "--net",
                    "--",
                    "/usr/bin/python3",
                    "-I",
                    "-B",
                    "-c",
                    _APP,
                    str(events),
                ),
                env={
                    "PATH": "/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "HOME": str(lease.root),
                    "DISPLAY": f":{lease.display}",
                    "XAUTHORITY": str(lease.authority),
                    "GDK_BACKEND": "x11",
                    "NO_AT_BRIDGE": "1",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=root,
                start_new_session=True,
                close_fds=True,
            )
            return app_process

        def claim_viewer(self, selected):
            return lease.claim_viewer(selected)

        def retire(self):
            nonlocal retired
            if lease is not None:
                lease.fence_viewer()
            if app_process is not None and app_process.poll() is None:
                app_process.terminate()
                try:
                    app_process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    app_process.kill()
                    app_process.wait(timeout=3)
            if browser_group is not None:
                if browser_dispatch and app_process is None:
                    return False
                if app_process is not None:
                    for stream in (app_process.stdin, app_process.stdout):
                        if stream is not None:
                            stream.close()
                if not browser_group.retire(dispatch_fenced=True):
                    return False
            retired = lease is not None and lease.retire()
            if retired:
                for path in (group, parent):
                    deadline = time.monotonic() + 5
                    while path.exists() and time.monotonic() < deadline:
                        try:
                            path.rmdir()
                        except OSError:
                            time.sleep(0.1)
                retired = not parent.exists()
            return retired

    class Factory:
        def require_qualified(self, selected):
            assert selected == scope  # Synthetic fixture only; never production registration.

        def reserve(self, selected, *, still_approved):
            nonlocal lease, browser_group
            assert selected == scope and still_approved()
            if signed_rootfs is not None:
                browser_group = NativeOwnerCgroup(group)
            lease = NativeOwnerDisplayLease(
                scope=scope,
                operator_root=root,
                xpra_sha256=XPRA_SHA,
                join_sha256=JOIN_SHA,
                resources=NativeOwnerCgroup(group),
                still_approved=still_approved,
            )
            lease.start()
            return Runtime()

    class Channel:
        def start(self, url, *, timeout):
            assert url == "https://fixture.example/" and timeout > 1 and app_process.poll() is None
            return {
                "phase": "native_browser_process_started"
            }  # GTK fixture readiness, not a browser claim.

    inbox = NativeOwnerApprovalInbox(owner)
    if factory_candidate is not None:
        assert signed_rootfs is not None and rootfs_verified
        # A deliberately independent fixture workspace/ledger and host pin;
        # never modify the live operator ledger or configured qualification.
        pin_root = Path("/run") / ("potbot-qt-fixture-pin-" + uuid4().hex[:8])
        pin_root.mkdir(mode=0o700)
        home = Path("/run") / ("potbot-qt-fixture-home-" + uuid4().hex[:8])
        home.mkdir(mode=0o700)
        qualification = pin_root / "qualification.json"
        raw = factory_candidate.read_bytes()
        factory_pin_sha = hashlib.sha256(raw).hexdigest()
        with os.fdopen(
            os.open(qualification, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as f:
            f.write(raw)
        image = "51fa6af0ca90adf27c18bf571ef71cfab059d83fabc411e4ef90eff510fb2108"
        ledger = WorkspaceLeaseLedger(pin_root / "fixture-ledger.sqlite", workspace_home=home)
        ledger.pin_image(
            owner.workspace_id,
            digest=image,
            image_ref="ghcr.io/synsphere/potbot-sandbox@sha256:" + image,
            build_commit="e6116db458402e144107a5582bad24606b8dfcb5",
            platform="linux/amd64",
            rootfs_path=signed_rootfs,
            qualification_sha256=factory_pin_sha,
        )
        runtime = SharedWorkspaceRuntime(
            image_digest=image,
            rootfs=signed_rootfs,
            home=home,
            qualification_sha256=factory_pin_sha,
        )
        actual_factory = QualifiedNativeOwnerRuntimeFactory(
            owner=owner,
            runtime=runtime,
            ledger=ledger,
            display_root=root,
            cgroup_root=group,
            qualification=qualification,
            qualification_sha256=factory_pin_sha,
            join_sha256=JOIN_SHA,
            xpra_sha256=XPRA_SHA,
        )
        actual_factory.require_qualified(scope)

    def sync_actual_factory():
        nonlocal lease, browser_group, app_process, retired
        if actual_factory is None:
            return
        reserved = actual_factory._reservations.get(scope.session)
        if reserved is None:
            return
        lease = reserved._display
        browser_group = reserved._browser_group
        if reserved._adapter is not None:
            app_process = reserved._adapter._process
        retired = reserved._retirement is True

    if broker:
        # Root-only test fixture: use the real host policy loader, exact
        # read-only pin ledger, root listener and unprivileged ASGI process.
        # Inject only the inert local TLS peer in the root test process.
        assert (
            actual_factory is not None
            and factory_candidate is not None
            and signed_rootfs is not None
        )
        import pwd
        import sys

        from qualify_native_owner_xpra import fixture_sandbox_evidence

        from potbot.tools import native_owner_operator_channel as channel_module
        from potbot.tools.native_owner_broker_service import load_host_configuration, root_listener

        ident = pwd.getpwnam("synoperator")
        channel_root = Path("/run") / ("potbot-native-qt-broker-" + uuid4().hex[:8])
        channel_root.mkdir(mode=0o750)
        os.chown(channel_root, 0, ident.pw_gid)
        channel_root.chmod(0o750)
        endpoint = channel_root / "controller.sock"
        status_file = channel_root / "fixture-status.json"
        key_file = pin_root / "fixture-key"
        policy_file = pin_root / "host-policy.json"

        def private_write(path, data):
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(data)

        private_write(key_file, key.encode("ascii"))
        config = {
            "workspaceId": str(owner.workspace_id),
            "principalId": str(owner.principal_id),
            "controllerUid": ident.pw_uid,
            "controllerGid": ident.pw_gid,
            "approvalKeyFile": str(key_file),
            "socket": str(endpoint),
            "ledger": str(pin_root / "fixture-ledger.sqlite"),
            "runtime": {
                "imageDigest": image,
                "qualificationSha256": factory_pin_sha,
                "rootfs": str(signed_rootfs),
                "home": str(home),
            },
            "displayRoot": str(root),
            "cgroupRoot": str(group),
            "qualification": str(qualification),
            "qualificationSha256": factory_pin_sha,
            "joinSha256": JOIN_SHA,
            "xpraSha256": XPRA_SHA,
        }
        private_write(policy_file, json.dumps(config).encode())
        ep, uid, gid, configured_owner, configured_key, actual_factory = load_host_configuration(
            policy_file
        )
        assert ep == endpoint and configured_owner == owner and configured_key == key
        original_life = channel_module.NativeOwnerLifecycle

        def synthetic_lifecycle(inbox_, scope_, url_, factory_):
            assert (
                scope_ == scope
                and url_ == "https://fixture.example/"
                and factory_ is actual_factory
            )
            return original_life(
                inbox_, scope_, url_, factory_, gateway_factory=SyntheticTlsGateway
            )

        channel_module.NativeOwnerLifecycle = synthetic_lifecycle
        child = None
        session = None
        thread = None

        def snapshot():
            nonlocal renderer_evidence
            sync_actual_factory()
            if (
                app_process is not None
                and app_process.poll() is None
                and browser_group is not None
                and not renderer_evidence.get("native_browser_sandbox_verified")
            ):
                renderer_evidence = fixture_sandbox_evidence(
                    app_process.pid, browser_group._root / browser_group._name
                )
            return {
                "workspace": str(owner.workspace_id),
                "events": [],
                "retired": retired,
                "gateway_closed": gateway_closed,
                "app_retired": app_process is not None and app_process.poll() is not None,
                "synthetic_tls_client_hellos": tls_hellos,
                "signed_browser": True,
                "renderer_evidence": renderer_evidence,
            }

        def write_status():
            tmp = channel_root / "fixture-status.tmp"
            tmp.write_text(json.dumps(snapshot()), encoding="utf8")
            os.chown(tmp, 0, ident.pw_gid)
            tmp.chmod(0o640)
            os.replace(tmp, status_file)

        try:
            with root_listener(endpoint, gid) as listener:
                listener.settimeout(15)
                write_status()
                scope_payload = {
                    "confirm": True,
                    "workspaceId": str(owner.workspace_id),
                    "principalId": str(owner.principal_id),
                    "sessionId": scope.session.hex,
                    "accountId": str(scope.account),
                    "taskSha256": scope.task_sha256,
                    "primaryHost": scope.primary_host,
                    "hosts": list(scope.hosts),
                    "url": "https://fixture.example/",
                }
                child = subprocess.Popen(
                    (
                        "/usr/sbin/runuser",
                        "-u",
                        ident.pw_name,
                        "--",
                        "/usr/bin/env",
                        f"PYTHONPATH={Path(__file__).resolve().parents[1] / 'src'}",
                        sys.executable,
                        "-B",
                        str(Path(__file__).resolve()),
                        "--bridge-child",
                        "--port",
                        str(port),
                        "--token",
                        token,
                        "--broker-socket",
                        str(endpoint),
                        "--status-file",
                        str(status_file),
                        "--fixture-key",
                        key,
                        "--scope-json",
                        json.dumps(scope_payload),
                    ),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                channel, _ = listener.accept()
                session = channel_module.NativeOwnerOperatorSession(
                    owner, actual_factory, controller_uid=uid, approval_key=key
                )
                thread = threading.Thread(target=session.serve, args=(channel,))
                thread.start()
                deadline = time.monotonic() + 170
                while child.poll() is None and time.monotonic() < deadline:
                    write_status()
                    time.sleep(0.1)
                if child.poll() is None:
                    child.terminate()
                out, err = child.communicate(timeout=10)
                thread.join(timeout=15)
                assert child.returncode == 0 and not thread.is_alive(), (
                    child.returncode,
                    err.decode(errors="replace")[-1000:],
                )
                child_evidence = json.loads(out.splitlines()[-1])
                assert (
                    child_evidence["unprivileged_bridge"]
                    and child_evidence["actual_http_prepare_approve"]
                )
                write_status()
                assert (
                    retired
                    and gateway_closed
                    and app_process is not None
                    and app_process.poll() is not None
                )
                assert not session.inbox.list(owner) and not session.active.is_set()
                group.rmdir()
                parent.rmdir()
                print(
                    json.dumps(
                        {
                            "fixture_only": True,
                            "production_qualified": False,
                            "exact_recipe_sha256": recipe_sha256(),
                            "fixture_pin_sha256": factory_pin_sha,
                            "concrete_factory_admitted": True,
                            "actual_host_policy_loader": True,
                            "actual_unprivileged_http_bridge": True,
                            "actual_root_listener": True,
                            "actual_root_operator_channel": True,
                            "rootfs_verified": rootfs_verified,
                            "renderer_evidence": renderer_evidence,
                            "synthetic_tls_client_hellos": tls_hellos,
                            "gateway_closed": gateway_closed,
                            "fixture_display_retired": retired,
                            "browser_cgroup_retired": retired,
                            "separate_display_browser_groups": lease is not None
                            and browser_group is not None,
                            "fixture_cgroup_root_removed": not parent.exists(),
                            "app_retired": app_process.poll() is not None,
                            "external_requests": 0,
                        }
                    ),
                    flush=True,
                )
            return 0
        finally:
            channel_module.NativeOwnerLifecycle = original_life
            if child is not None and child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
            if session is not None:
                session.authority.shutdown()
            if thread is not None:
                thread.join(timeout=15)
            # Explicit fixture metadata only; never remove a live runtime root.
            for path in (status_file, channel_root / "fixture-status.tmp"):
                path.unlink(missing_ok=True)
            if channel_root.exists():
                channel_root.rmdir()
            sync_actual_factory()
            # Only remove verified empty exact cgroup directories.
            if retired or lease is None:
                for path in (group, parent):
                    if path.exists():
                        path.rmdir()

    life = NativeOwnerLifecycle(
        inbox,
        scope,
        "https://fixture.example/",
        actual_factory or Factory(),
        **(
            {"gateway_factory": SyntheticTlsGateway}
            if signed_rootfs is not None
            else {"gateway_factory": lambda _: Gateway(), "channel_factory": lambda *_: Channel()}
        ),
    )
    authority = NativeOwnerViewerAuthority(inbox, healthy=lambda: True)
    api = FastAPI()

    def auth(value):
        if not isinstance(value, str) or not secrets.compare_digest(value, "Bearer " + token):
            raise HTTPException(401)

    register_native_owner_viewer_routes(
        api,
        authority=authority,
        authenticate=auth,
        allowed_origins=frozenset({ORIGIN}),
        approval_key=key,
        operator_healthy=lambda: True,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            api,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
            timeout_graceful_shutdown=8,
        )
    )
    active = None

    @api.get("/fixture/status")
    def status(authorization: str | None = Header(default=None)):
        nonlocal renderer_evidence
        auth(authorization)
        sync_actual_factory()
        if (
            signed_rootfs is not None
            and app_process is not None
            and app_process.poll() is None
            and browser_group is not None
            and not renderer_evidence.get("native_browser_sandbox_verified")
        ):
            from qualify_native_owner_xpra import fixture_sandbox_evidence

            renderer_evidence = fixture_sandbox_evidence(
                app_process.pid, browser_group._root / browser_group._name
            )
        return {
            "workspace": str(owner.workspace_id),
            "rows": inbox.list(owner),
            "events": events.read_text().splitlines(),
            "retired": retired,
            "gateway_closed": gateway_closed,
            "app_retired": app_process is not None and app_process.poll() is not None,
            "synthetic_tls_client_hellos": tls_hellos,
            "signed_browser": signed_rootfs is not None,
            "renderer_evidence": renderer_evidence,
        }

    @api.post("/fixture/proof")
    def proof(authorization: str | None = Header(default=None)):
        auth(authorization)
        issued = int(time.time())
        nonce = uuid4().hex
        return {
            "nonce": nonce,
            "issued": issued,
            "proof": sign_native_owner_viewer(
                key, owner, active["id"], active["revision"], active["scopeSha256"], nonce, issued
            ),
        }

    @api.post("/fixture/revoke")
    def revoke(authorization: str | None = Header(default=None)):
        auth(authorization)
        return inbox.decide(
            owner, active["id"], active["revision"], active["scopeSha256"], "revoke-native-owner"
        )

    @api.post("/fixture/stop")
    def stop(authorization: str | None = Header(default=None)):
        auth(authorization)
        server.should_exit = True
        return {"stopping": True}

    watchdog = threading.Timer(180, lambda: setattr(server, "should_exit", True))
    watchdog.daemon = True
    watchdog.start()
    try:
        pending = authority.register(life)
        active = inbox.decide(
            owner,
            pending["id"],
            pending["revision"],
            pending["scopeSha256"],
            "approve-opaque-host-scope",
        )
        print("SYNTHETIC QT RELAY READY", flush=True)
        server.run()
    finally:
        watchdog.cancel()
        authority.shutdown()
        sync_actual_factory()
        if actual_factory is not None and retired:
            group.rmdir()
            parent.rmdir()
        elif actual_factory is None and lease is not None and not retired:
            Runtime().retire()
        if lease is None:
            for path in (group, parent):
                if path.exists():
                    path.rmdir()
        print(
            json.dumps(
                {
                    "fixture_only": True,
                    "gateway_closed": gateway_closed,
                    "fixture_display_retired": retired,
                    "fixture_cgroup_root_removed": not parent.exists(),
                    "app_retired": app_process is not None and app_process.poll() is not None,
                    "events": events.read_text().splitlines(),
                    "signed_worker_verified": rootfs_verified,
                    "concrete_factory_admitted": actual_factory is not None
                    and factory_pin_sha is not None,
                    "fixture_pin_sha256": factory_pin_sha,
                    "exact_recipe_sha256": recipe_sha256() if signed_rootfs is not None else None,
                    "synthetic_tls_client_hellos": tls_hellos,
                    "renderer_evidence": renderer_evidence,
                    "separate_display_browser_groups": browser_group is not None
                    and lease is not None,
                    "browser_cgroup_retired": retired if signed_rootfs is not None else None,
                    "external_requests": 0,
                    "production_qualified": False,
                }
            ),
            flush=True,
        )
    return 0 if retired else 1


def bridge_child(
    port: int, token: str, endpoint: Path, status_file: Path, key: str, scope: dict
) -> int:
    """Actual unprivileged production bridge plus fixture-only metadata endpoints."""
    import sys

    sys.path.append("/usr/lib/python3/dist-packages")
    from uuid import UUID

    import uvicorn
    from fastapi import Header, HTTPException
    from fastapi.testclient import TestClient

    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.browser_approval_proof import (
        sign_native_owner_approval,
        sign_native_owner_preparation,
        sign_native_owner_viewer,
    )
    from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorClient
    from potbot.tools.x11_workspace_server import create_app
    from potbot.tools.xpra_app_sessions import XpraApplicationSupervisor

    assert os.geteuid() != 0
    owner = WorkspaceContext(UUID(scope["workspaceId"]), UUID(scope["principalId"]))
    remote = NativeOwnerOperatorClient.connect(endpoint, owner, approval_key=key)

    class Display:
        workspace_id = owner.workspace_id
        readonly_mode = True

        def environment(self):
            return {}

    class Apps:
        principal_id = owner.principal_id
        operator_attachment = None
        _stop = threading.Event()
        native_owner_operator = remote
        native_owner_viewers = remote
        list_native_owner_approvals = XpraApplicationSupervisor.list_native_owner_approvals
        decide_native_owner_approval = XpraApplicationSupervisor.decide_native_owner_approval
        prepare_native_owner_approval = XpraApplicationSupervisor.prepare_native_owner_approval

    api = create_app(Display(), token, ORIGIN, Apps(), browser_approval_key=key)
    h = {"Authorization": "Bearer " + token, "Origin": ORIGIN}
    base = "/v1/xpra/native-owner-approvals"
    client = TestClient(api)

    def auth(value):
        if value != "Bearer " + token:
            raise HTTPException(401)

    def signed_headers(issued, proof):
        return {**h, "X-Potbot-Approval-Time": str(issued), "X-Potbot-Approval-Proof": proof}

    try:
        issued = int(time.time())
        proof = sign_native_owner_preparation(key, owner, scope, issued)
        pending = client.post(base + "/prepare", json=scope, headers=signed_headers(issued, proof))
        assert pending.status_code == 200, pending.status_code
        row = pending.json()["result"]

        def decide(row, decision):
            issued = int(time.time())
            proof = sign_native_owner_approval(
                key, owner, row["id"], row["revision"], row["scopeSha256"], decision, issued
            )
            response = client.post(
                base + "/" + row["id"],
                headers=signed_headers(issued, proof),
                json={
                    "confirm": True,
                    "decision": decision,
                    "revision": row["revision"],
                    "scopeSha256": row["scopeSha256"],
                },
            )
            assert response.status_code == 200, response.status_code
            return response.json()["result"]

        active = decide(row, "approve-opaque-host-scope")
        server = uvicorn.Server(
            uvicorn.Config(
                api,
                host="127.0.0.1",
                port=port,
                log_level="error",
                access_log=False,
                timeout_graceful_shutdown=8,
            )
        )

        @api.get("/fixture/status")
        def status(authorization: str | None = Header(default=None)):
            auth(authorization)
            rows = remote.list()
            deadline = time.monotonic() + 4
            while True:
                meta = json.loads(status_file.read_bytes())
                if rows or meta["retired"] or time.monotonic() > deadline:
                    break
                time.sleep(0.05)
            return {**meta, "rows": rows}

        @api.post("/fixture/proof")
        def proof(authorization: str | None = Header(default=None)):
            auth(authorization)
            issued = int(time.time())
            nonce = uuid4().hex
            return {
                "nonce": nonce,
                "issued": issued,
                "proof": sign_native_owner_viewer(
                    key,
                    owner,
                    active["id"],
                    active["revision"],
                    active["scopeSha256"],
                    nonce,
                    issued,
                ),
            }

        @api.post("/fixture/revoke")
        def revoke(authorization: str | None = Header(default=None)):
            auth(authorization)
            return decide(active, "revoke-native-owner")

        @api.post("/fixture/stop")
        def stop(authorization: str | None = Header(default=None)):
            auth(authorization)
            server.should_exit = True
            return {"stopping": True}

        watchdog = threading.Timer(150, lambda: setattr(server, "should_exit", True))
        watchdog.daemon = True
        watchdog.start()
        try:
            server.run()
        finally:
            watchdog.cancel()
        print(
            json.dumps({"unprivileged_bridge": True, "actual_http_prepare_approve": True}),
            flush=True,
        )
    finally:
        client.close()
        remote.shutdown()
    return 0


def desktop(port: int, token: str, signed_browser: bool = False) -> int:
    import httpx
    from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

    from potbot.api import native_approvals as approvals
    from potbot.api.home_viewer import open_native_owner_approval
    from potbot.api.native_approvals import Approvals, Inbox, parse_native_owner

    base = f"http://127.0.0.1:{port}"
    auth = {"Authorization": "Bearer " + token}
    client = httpx.Client(base_url=base, headers=auth, trust_env=False, timeout=20)
    initial = client.get("/fixture/status").json()
    workspace = initial["workspace"]
    row = parse_native_owner(initial["rows"][0], workspace)
    evidence = {
        "fixture_only": True,
        "qt_decoder": False,
        "rendered_pixels": False,
        "input_enabled": False,
        "key_verified": False,
        "button_verified": False,
        "revoke_verified": False,
        "one_use_ticket": False,
        "remote_origin_rejected": False,
        "production_qualified": False,
    }
    approvals.XPRA_PORT = port  # Isolated process only; no live port or config changes.

    class FixtureApprovals(Approvals):
        def inventory(self):
            s = client.get("/fixture/status").json()
            return Inbox(workspace, tuple(parse_native_owner(r, workspace) for r in s["rows"]), ())

        def request(self, selected, tail="", body=None, **kwargs):
            assert (
                selected == workspace
                and tail == "/" + row.id
                and body["decision"] == "open-native-owner"
            )
            p = client.post("/fixture/proof").json()
            h = {
                "Origin": ORIGIN,
                "X-Potbot-Viewer-Time": str(p["issued"]),
                "X-Potbot-Viewer-Nonce": p["nonce"],
                "X-Potbot-Viewer-Proof": p["proof"],
            }
            path = "/v1/xpra/native-owner-viewers/" + row.id
            evidence["remote_origin_rejected"] = (
                client.post(
                    path, json=body, headers={**h, "Origin": "https://fixture.invalid"}
                ).status_code
                == 403
            )
            r = client.post(path, json=body, headers=h)
            r.raise_for_status()
            v = r.json()
            evidence["one_use_ticket"] = client.post(path, json=body, headers=h).status_code == 409
            return {
                "approvalId": v["approvalId"],
                "workspaceId": v["workspaceId"],
                "revision": v["revision"],
                "scopeSha256": v["scopeSha256"],
                "wsUrl": f"ws://127.0.0.1:{port}/v1/xpra/native-owner/ws?ticket=" + v["ticket"],
                "ownerControl": v["ownerControl"],
            }

    application = QApplication([])
    window = QMainWindow()
    window.setCentralWidget(QWidget())
    window.resize(800, 600)
    window.show()
    viewer = None

    def wait(predicate, seconds=25):
        stop = time.monotonic() + seconds
        while time.monotonic() < stop:
            application.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def js(page, script):
        got = []
        page.runJavaScript(script, lambda value: got.append(value))
        assert wait(lambda: bool(got), 5)
        return got[0]

    try:
        viewer = open_native_owner_approval(
            window, FixtureApprovals(workspace=lambda: workspace), workspace, row
        )
        assert wait(lambda: viewer.docks and viewer.input_enabled, 30)
        dock = next(iter(viewer.docks.values()))
        if not signed_browser:
            assert "Potbot synthetic owner protocol fixture" in dock.windowTitle()
        page = dock.view.page()
        evidence["qt_decoder"] = True
        evidence["signed_browser"] = signed_browser

        def pixels():
            v = js(
                page,
                "(()=>{const c=document.querySelector('canvas');const ctx=c.getContext('2d');return JSON.stringify([c.width,c.height,document.querySelector('footer').textContent,c.toDataURL().length,Array.from(ctx.getImageData(Math.floor(c.width/2),Math.floor(c.height/2),1,1).data)])})()",
            )
            if not isinstance(v, str) or not v:
                return False
            v = json.loads(v)
            evidence["synthetic_canvas_observation"] = v
            return bool(
                v[0] >= 320
                and v[1] >= 160
                and "Input enabled" in v[2]
                and v[3] > 1000
                and v[4][3] == 255
            )

        assert wait(pixels, 15)
        evidence["rendered_pixels"] = True
        evidence["input_enabled"] = True
        if signed_browser:
            # Real signed browser in a fixture-only TLS error page; no certificate
            # bypass, no navigation, no account. Verify a rendered browser frame,
            # TLS ClientHello passed through the real gateway and exact revocation.
            assert wait(
                lambda: client.get("/fixture/status").json()["synthetic_tls_client_hellos"] > 0, 15
            )
            evidence["synthetic_tls_client_hello_verified"] = True
            assert wait(
                lambda: (
                    client.get("/fixture/status")
                    .json()["renderer_evidence"]
                    .get("native_browser_sandbox_verified")
                    is True
                ),
                20,
            )
            evidence["native_renderer_sandbox_verified"] = True
            result = client.post("/fixture/revoke")
            result.raise_for_status()
            assert result.json()["state"] == "revoked"
            assert wait(lambda: viewer.closed, 10)
            state = client.get("/fixture/status").json()
            evidence["revoke_verified"] = (
                state["retired"]
                and state["gateway_closed"]
                and state["app_retired"]
                and not state["rows"]
            )
            return (
                0
                if all(
                    evidence[k]
                    for k in (
                        "qt_decoder",
                        "rendered_pixels",
                        "input_enabled",
                        "revoke_verified",
                        "one_use_ticket",
                        "remote_origin_rejected",
                        "synthetic_tls_client_hello_verified",
                        "native_renderer_sandbox_verified",
                    )
                )
                else 1
            )
        # Only the synthetic target: exercise local Qt canvas -> hub -> Xpra control adapter.
        js(
            page,
            "(()=>{const c=document.querySelector('canvas');c.focus();for(const t of ['keydown','keyup'])c.dispatchEvent(new KeyboardEvent(t,{key:'a',code:'KeyA',bubbles:true}));return true})()",
        )
        assert wait(lambda: "key:97" in client.get("/fixture/status").json()["events"], 8)
        evidence["key_verified"] = True
        js(
            page,
            "(()=>{const c=document.querySelector('canvas'),r=c.getBoundingClientRect();for(const t of ['mousedown','mouseup'])c.dispatchEvent(new MouseEvent(t,{button:0,clientX:r.left+r.width/2,clientY:r.top+r.height/2,bubbles:true}));return true})()",
        )
        assert wait(lambda: "button:1" in client.get("/fixture/status").json()["events"], 8)
        evidence["button_verified"] = True
        result = client.post("/fixture/revoke")
        result.raise_for_status()
        assert result.json()["state"] == "revoked"
        assert wait(lambda: viewer.closed, 10)
        state = client.get("/fixture/status").json()
        evidence["revoke_verified"] = (
            state["retired"]
            and state["gateway_closed"]
            and state["app_retired"]
            and not state["rows"]
        )
        return (
            0
            if all(
                evidence[k]
                for k in (
                    "qt_decoder",
                    "rendered_pixels",
                    "input_enabled",
                    "key_verified",
                    "button_verified",
                    "revoke_verified",
                    "one_use_ticket",
                    "remote_origin_rejected",
                )
            )
            else 1
        )
    finally:
        if viewer is not None:
            viewer.close()
        try:
            client.post("/fixture/stop")
        except httpx.HTTPError:
            pass
        application.processEvents()
        window.close()
        client.close()
        print(json.dumps(evidence, sort_keys=True), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--desktop", action="store_true")
    mode.add_argument("--bridge-child", action="store_true")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--signed-rootfs", type=Path)
    parser.add_argument("--signed-browser", action="store_true")
    parser.add_argument("--factory-candidate", type=Path)
    parser.add_argument("--broker", action="store_true")
    parser.add_argument("--broker-socket", type=Path)
    parser.add_argument("--status-file", type=Path)
    parser.add_argument("--fixture-key")
    parser.add_argument("--scope-json")
    args = parser.parse_args()
    raise SystemExit(
        serve(args.port, args.token, args.signed_rootfs, args.factory_candidate, args.broker)
        if args.serve
        else bridge_child(
            args.port,
            args.token,
            args.broker_socket,
            args.status_file,
            args.fixture_key,
            json.loads(args.scope_json),
        )
        if args.bridge_child
        else desktop(args.port, args.token, args.signed_browser)
    )
