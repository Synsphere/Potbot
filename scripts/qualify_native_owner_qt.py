"""Synthetic real private Xpra to Potbot Qt relay acceptance, no account or external egress.

Run --serve in the Linux operator fixture, --desktop on the Windows host.
The fixture-only factory creates a disposable GTK target, never a real browser
or a production qualification. Actual inbox, HMAC, ticket, relay and Qt decoder
are exercised. The small fixture service adapter stands in for the BFF only.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

ORIGIN = "http://127.0.0.1:3100"
XPRA_SHA = "9ad9efcd5d4ea37d4a9282d2677eb6221e95ec34c87f455acdd5e3769cdbe89b"
JOIN_SHA = "3474b6812a9db4b76fcf70c02d822f2b98e792fe66defecab5ed8c2ad7e8fb19"


def serve(port: int, token: str) -> int:
    import uvicorn
    from fastapi import FastAPI, Header, HTTPException
    from qualify_native_owner_protocol import _APP

    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.browser_approval_proof import sign_native_owner_viewer
    from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
    from potbot.tools.native_owner_cgroup import NativeOwnerCgroup
    from potbot.tools.native_owner_display import NativeOwnerDisplayLease
    from potbot.tools.native_owner_lifecycle import NativeOwnerLifecycle
    from potbot.tools.native_owner_viewer import NativeOwnerViewerAuthority
    from potbot.tools.native_owner_viewer_routes import register_native_owner_viewer_routes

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
            return lease is not None and lease.healthy()

        def start(self, path, approved):
            nonlocal app_process
            assert path == root / "no-network-fixture" and approved()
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
            if app_process is not None and app_process.poll() is None:
                app_process.terminate()
                try:
                    app_process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    app_process.kill()
                    app_process.wait(timeout=3)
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
            nonlocal lease
            assert selected == scope and still_approved()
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
    life = NativeOwnerLifecycle(
        inbox,
        scope,
        "https://fixture.example/",
        Factory(),
        gateway_factory=lambda _: Gateway(),
        channel_factory=lambda *_: Channel(),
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
        auth(authorization)
        return {
            "workspace": str(owner.workspace_id),
            "rows": inbox.list(owner),
            "events": events.read_text().splitlines(),
            "retired": retired,
            "gateway_closed": gateway_closed,
            "app_retired": app_process is not None and app_process.poll() is not None,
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
        if lease is not None and not retired:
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
                    "production_qualified": False,
                }
            ),
            flush=True,
        )
    return 0 if retired else 1


def desktop(port: int, token: str) -> int:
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
        assert "Potbot synthetic owner protocol fixture" in dock.windowTitle()
        page = dock.view.page()
        evidence["qt_decoder"] = True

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
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--token", required=True)
    args = parser.parse_args()
    raise SystemExit(serve(args.port, args.token) if args.serve else desktop(args.port, args.token))
