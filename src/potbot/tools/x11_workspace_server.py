"""Workspace-scoped Xpra-only X server and authenticated binary WebSocket relay.

One Xpra seamless X11 server per workspace/sandbox, with the X socket and
Xauthority supplied to admitted processes. This process never starts Xvfb,
uses XTEST, captures PNG frames, or exposes a desktop framebuffer.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hmac
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import websockets
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketDisconnect, WebSocketState
from websockets.exceptions import InvalidHandshake

if TYPE_CHECKING:
    from potbot.tools.xpra_app_sessions import XpraApplicationSupervisor

from potbot.tools.xpra_operator_fence_s14 import XpraOperatorFence
from potbot.tools.xpra_seamless import XpraSeamlessSession


class XpraBridgeError(RuntimeError):
    """Xpra-only session or transport not ready."""


class WorkspaceXServer:
    """Own display allocation, Xpra process and one-time browser stream tickets."""

    def __init__(
        self,
        workspace_id: UUID,
        sandbox_root: Path,
        *,
        display: int | None = None,
        xpra_executable: str = "xpra",
        readonly_mode: bool = False,
        session_factory: Callable[..., XpraSeamlessSession] | None = None,
    ) -> None:
        if not isinstance(workspace_id, UUID):
            raise ValueError("workspace ID must be a UUID")
        selected = Path(sandbox_root)
        root = selected.resolve(strict=True)
        if not root.is_dir() or selected.is_symlink():
            raise ValueError("sandbox root must be a provisioned directory")
        if display is not None and (type(display) is not int or not 100 <= display <= 999):
            raise ValueError("invalid workspace display number")
        self.workspace_id, self.sandbox_root = workspace_id, root
        self.display_number = self._requested_display = display
        if type(readonly_mode) is not bool:
            raise ValueError("invalid Xpra readonly mode")
        self.readonly_mode = readonly_mode
        self.xpra_executable = xpra_executable
        # Only the installed service composes a session adapter; no client can
        # select it. Existing sandbox/audit callers retain the same default.
        self.session_factory = session_factory or XpraSeamlessSession
        self.auth_file = root / ".potbot" / "x11" / "Xauthority"
        self.session_file = root / ".potbot" / "x11" / "session.json"
        self._xpra: XpraSeamlessSession | None = None
        # Operator-owned; selected by private policy.
        self.gui_audit_factory: Callable[..., Any] | None = None
        self._runtime_lock: int | None = None
        self._display_lock: int | None = None
        self._owned_session = False
        self._owned_auth = False
        self._tickets: dict[str, float] = {}
        self._ticket_lock = threading.Lock()

    @property
    def display(self) -> str:
        if self.display_number is None:
            raise XpraBridgeError("workspace Xpra server is not running")
        return f":{self.display_number}"

    @property
    def socket_path(self) -> Path:
        if self.display_number is None:
            raise XpraBridgeError("workspace Xpra display not allocated")
        return Path(f"/tmp/.X11-unix/X{self.display_number}")

    def _claim_display(self) -> int:
        root = Path(f"/tmp/potbot-x-display-locks-{os.getuid()}")
        if root.is_symlink():
            raise XpraBridgeError("display lock root is symlinked")
        root.mkdir(mode=0o700, exist_ok=True)
        if root.stat().st_uid != os.getuid():
            raise XpraBridgeError("display lock owner mismatch")
        for number in [self._requested_display] if self._requested_display else range(410, 950):
            assert number is not None
            fd = os.open(root / f"X{number}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if os.path.lexists(f"/tmp/.X11-unix/X{number}") or os.path.lexists(
                    f"/tmp/.X{number}-lock"
                ):
                    os.close(fd)
                    continue
                self._display_lock = fd
                return number
            except BlockingIOError:
                os.close(fd)
        raise XpraBridgeError("no private X11 display available")

    def _session_document(self, display: str) -> dict[str, object]:
        return {
            "schema_version": 3,
            "workspace_id": str(self.workspace_id),
            "display": display,
            "socket_path": f"/tmp/.X11-unix/X{display[1:]}",
            "xauthority": str(self.auth_file),
            "transport": "xpra-native-binary",
            "frame_transport": "xpra-html5",
        }

    @staticmethod
    def _require_abandoned_display(display: str) -> None:
        address = f"/tmp/.X11-unix/X{display[1:]}"
        if os.path.lexists(address):
            info = os.lstat(address)
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("previous X11 socket ownership is unclear")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.15)
                try:
                    probe.connect(address)
                except (FileNotFoundError, ConnectionRefusedError):
                    pass
                else:
                    raise ValueError("previous X11 server is still listening")
        with open("/proc/net/unix", encoding="utf-8", errors="surrogateescape") as live_sockets:
            if any(
                fields[7].strip() in (address, "@" + address)
                for line in live_sockets
                if len(fields := line.split(maxsplit=7)) == 8
            ):
                raise ValueError("previous X11 socket is still bound")
        lock = Path(f"/tmp/.X{display[1:]}-lock")
        try:
            fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return
        with os.fdopen(fd, "rb") as handle:
            meta = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.getuid()
                or not 1 <= meta.st_size <= 32
            ):
                raise ValueError("previous X11 lock ownership is unclear")
            raw = handle.read(33).strip()
        if not re.fullmatch(rb"[1-9][0-9]{0,9}", raw) or int(raw) >= 2**31:
            raise ValueError("previous X11 lock does not identify a process")
        try:
            os.kill(int(raw), 0)
        except ProcessLookupError:
            return
        raise ValueError("previous X11 lock still names a live process")

    def _reconcile_inactive_receipt(self) -> None:
        # The caller holds the workspace runtime lock. Recover only our
        # ephemeral metadata, leaving X sockets, logs and foreign state alone.
        message = "stale workspace Xpra session requires reconciliation"
        try:
            fd = os.open(self.session_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return
        except OSError:
            raise XpraBridgeError(message) from None
        try:
            with os.fdopen(fd, "rb") as source:
                meta = os.fstat(source.fileno())
                if (
                    not stat.S_ISREG(meta.st_mode)
                    or stat.S_IMODE(meta.st_mode) != 0o600
                    or meta.st_uid != os.getuid()
                    or meta.st_nlink != 1
                    or not 0 < meta.st_size <= 2048
                ):
                    raise ValueError()
                record = json.loads(source.read(2049))
            display = record.get("display") if isinstance(record, dict) else None
            if (
                not isinstance(display, str)
                or not re.fullmatch(r":[1-9][0-9]{2}", display)
                or record != self._session_document(display)
            ):
                raise ValueError()
            # Leave kernel paths in place. The allocator skips both locks and
            # sockets when it claims a fresh display.
            self._require_abandoned_display(display)
            current = self.session_file.lstat()
            if not os.path.samestat(current, meta) or current.st_ctime_ns != meta.st_ctime_ns:
                raise ValueError()
            self.session_file.unlink()
        except (OSError, ValueError):
            raise XpraBridgeError(message) from None

    def start(self) -> None:
        if self._xpra is not None:
            raise XpraBridgeError("workspace Xpra session already started")
        runtime = self.auth_file.parent
        if runtime.is_symlink() or self.auth_file.is_symlink() or self.session_file.is_symlink():
            raise XpraBridgeError("workspace runtime is symlinked")
        runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(runtime, 0o700)
        self._runtime_lock = os.open(
            runtime / "runtime.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            fcntl.flock(self._runtime_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._runtime_lock)
            self._runtime_lock = None
            raise XpraBridgeError("another Xpra session owns this workspace") from None
        try:
            self._reconcile_inactive_receipt()
            self.display_number = self._claim_display()
            self.auth_file.unlink(missing_ok=True)
            result = subprocess.run(
                [
                    "xauth",
                    "-f",
                    str(self.auth_file),
                    "add",
                    self.display,
                    "MIT-MAGIC-COOKIE-1",
                    secrets.token_hex(16),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                raise XpraBridgeError("cannot provision workspace Xauthority")
            self._owned_auth = True
            # Sandbox X11 clients have their own UTS hostname. Preserve the
            # exact display and cookie but make its address family independent
            # of that hostname. The sandbox receives only this display socket.
            xauth = ["xauth", "-f", str(self.auth_file)]
            listed = subprocess.run(
                [*xauth, "nlist", self.display],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            lines = listed.stdout.splitlines()
            if (
                listed.returncode
                or len(lines) != 1
                or not re.fullmatch(rb"0100 [0-9a-fA-F ]+", lines[0])
            ):
                raise XpraBridgeError("workspace Xauthority local record unavailable")
            merged = subprocess.run(
                [*xauth, "nmerge", "-"],
                input=b"ffff" + lines[0][4:] + b"\n",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            if merged.returncode:
                raise XpraBridgeError("cannot provision sandbox Xauthority")
            os.chmod(self.auth_file, 0o600)
            self._xpra = self.session_factory(
                self.sandbox_root,
                self.display,
                self.auth_file,
                binary=self.xpra_executable,
                readonly_mode=self.readonly_mode,
                gui_audit_factory=self.gui_audit_factory,
            )
            self._xpra.start()
            payload = json.dumps(self._session_document(self.display))
            fd = os.open(
                self.session_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            self._owned_session = True
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            self.stop()
            raise

    def environment(self) -> dict[str, str]:
        if self._xpra is None or not self._xpra.running or not self.socket_path.is_socket():
            raise XpraBridgeError("workspace Xpra server is not running")
        return {
            "DISPLAY": self.display,
            "XAUTHORITY": str(self.auth_file),
            "POTBOT_X11_SOCKET": str(self.socket_path),
        }

    def sandbox_mount_plan(self) -> dict[str, object]:
        self.environment()
        return {
            "workspace_id": str(self.workspace_id),
            "mounts": [
                {
                    "source": str(self.socket_path),
                    "target": str(self.socket_path),
                    "readonly": False,
                },
                {
                    "source": str(self.auth_file),
                    "target": "/run/potbot/Xauthority",
                    "readonly": True,
                },
            ],
            "environment": {"DISPLAY": self.display, "XAUTHORITY": "/run/potbot/Xauthority"},
            "isolation_profile_required": "x11-workspace-private-unix-v1",
            "automatically_admitted": False,
        }

    @property
    def xpra_protocol_socket(self) -> Path:
        self.environment()
        assert self._xpra is not None
        return self._xpra.protocol_socket

    def ticket(self) -> str:
        self.environment()
        secret = secrets.token_urlsafe(32)
        with self._ticket_lock:
            now = time.monotonic()
            self._tickets = {k: t for k, t in self._tickets.items() if t > now}
            if len(self._tickets) >= 64:
                raise XpraBridgeError("Xpra ticket admission limit reached")
            self._tickets[secret] = now + 30
        return secret

    def consume_ticket(self, secret: str) -> bool:
        if not isinstance(secret, str) or len(secret) > 128:
            return False
        with self._ticket_lock:
            deadline = self._tickets.pop(secret, 0)
        return deadline > time.monotonic()

    def stop(self) -> None:
        with self._ticket_lock:
            self._tickets.clear()
        xpra, self._xpra = self._xpra, None
        if xpra is not None:
            xpra.stop()
        if self._owned_session:
            self.session_file.unlink(missing_ok=True)
            self._owned_session = False
        if self._owned_auth:
            self.auth_file.unlink(missing_ok=True)
            self._owned_auth = False
        for name in ("_runtime_lock", "_display_lock"):
            fd = getattr(self, name)
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                setattr(self, name, None)


def create_app(
    server: WorkspaceXServer,
    token: str,
    allowed_origin: str | tuple[str, ...],
    apps: XpraApplicationSupervisor | None = None,
    operator_fence: XpraOperatorFence | None = None,
    *,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    home_browser_authorize: Callable[[str | None], None] | None = None,
    browser_approval_key: str | None = None,
) -> FastAPI:
    """Private HTTP admission and one-use WebSocket relay to Xpra over AF_UNIX."""
    if not isinstance(token, str) or len(token) < 32 or "\n" in token:
        raise ValueError("Xpra bridge needs a private service bearer")
    origins = (allowed_origin,) if isinstance(allowed_origin, str) else allowed_origin
    if not origins or not all(
        origin.startswith(("http://127.0.0.1:", "http://localhost:", "https://"))
        for origin in origins
    ):
        raise ValueError("Xpra browser origin must be explicitly trusted")
    allowed_origins = frozenset(origins)
    app = FastAPI(
        title="Potbot Xpra Workspace Relay",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    def authenticate(authorization: str | None) -> None:
        if authorization is None or not hmac.compare_digest(authorization, "Bearer " + token):
            raise HTTPException(401, "Xpra service authentication required")
        if operator_fence is not None and not operator_fence.healthy():
            raise HTTPException(503, "workspace operator is unavailable")

    @app.get("/v1/xpra/status")
    def status(authorization: str | None = Header(default=None)) -> dict[str, object]:
        authenticate(authorization)
        server.environment()
        return {
            "workspaceId": str(server.workspace_id),
            "available": True,
            "transport": "xpra-native-binary",
            "windowPresentation": "dockview",
            "xpraReadOnly": server.readonly_mode,
            "agentPrivateDisplaysEnabled": bool(
                apps is not None and getattr(apps, "agent_displays", None) is not None
            ),
        }

    @app.post("/v1/xpra/tickets")
    def tickets(authorization: str | None = Header(default=None)) -> JSONResponse:
        authenticate(authorization)
        return JSONResponse(
            {
                "workspaceId": str(server.workspace_id),
                "ticket": server.ticket(),
                "expiresInSeconds": 30,
            },
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/xpra/apps")
    def list_apps(authorization: str | None = Header(default=None)) -> JSONResponse:
        authenticate(authorization)
        if apps is None:
            data = {
                "workspaceId": str(server.workspace_id),
                "configured": False,
                "choices": [],
                "sessions": [],
                "xpraReadOnly": server.readonly_mode,
            }
        else:
            data = {
                "workspaceId": str(server.workspace_id),
                "configured": True,
                "choices": apps.choices(),
                "sessions": apps.list_sessions(),
                "xpraReadOnly": server.readonly_mode,
            }
        return JSONResponse(data, headers={"Cache-Control": "private, no-store"})

    from potbot.domain.errors import DomainError

    # S41 operator-only read-only agent-view admission.
    agent_streams = None
    if apps is not None and getattr(apps, "agent_displays", None) is not None:
        from potbot.tools.agent_xpra_streams import AgentXpraTicketAuthority

        agent_streams = AgentXpraTicketAuthority(server, apps)

    @app.post("/v1/xpra/apps")
    async def launch_app(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if apps is None:
            raise HTTPException(503, "qualified application launcher not configured")
        if int(request.headers.get("content-length", "0") or "0") > 2048:
            raise HTTPException(413, "application request too large")
        body = await request.body()
        if len(body) > 2048:
            raise HTTPException(413, "application request too large")
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(400, "invalid application request") from None
        if not isinstance(data, dict) or set(data) != {"kind"} or not isinstance(data["kind"], str):
            raise HTTPException(400, "only an approved application kind may be submitted")
        try:
            result = await run_in_threadpool(apps.start, data["kind"])
        except (ValueError, RuntimeError, DomainError, OSError):
            # Never expose sandbox roots, Xauthority, command paths or leases.
            raise HTTPException(409, "application admission rejected") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "session": result},
            status_code=201,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/xpra/apps/{session_id}/browser/lease")
    def browser_lease_status(
        session_id: str, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        authenticate(authorization)
        if apps is None:
            raise HTTPException(503, "browser reservations not configured")
        try:
            result = apps.browser_reservation(session_id)
        except (ValueError, RuntimeError, DomainError, OSError):
            raise HTTPException(503, "browser reservation unavailable") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), **result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/apps/{session_id}/browser/lease")
    async def browser_lease_update(
        session_id: str, request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if apps is None:
            raise HTTPException(503, "browser reservations not configured")
        if int(request.headers.get("content-length", "0") or "0") > 400:
            raise HTTPException(413, "reservation request exceeds limit")
        raw = await request.body()
        if len(raw) > 400:
            raise HTTPException(413, "reservation request exceeds limit")
        try:
            body = json.loads(raw)
            if (
                not isinstance(body, dict)
                or body.get("action") not in {"acquire", "renew", "release"}
                or set(body)
                != ({"action"} if body.get("action") == "acquire" else {"action", "token"})
            ):
                raise ValueError()
            result = await run_in_threadpool(
                apps.browser_reservation, session_id, body["action"], body.get("token")
            )
        except (ValueError, RuntimeError, DomainError, OSError):
            raise HTTPException(409, "reservation denied or fenced") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), **result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/xpra/browser-approvals")
    async def browser_approvals(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if (
            apps is None
            or request.query_params
            or len(request.headers.getlist("authorization")) != 1
        ):
            raise HTTPException(503, "Browser approval inbox unavailable")
        try:
            rows = await asyncio.to_thread(apps.list_browser_approvals)
            standing = await asyncio.to_thread(apps.list_standing_browser_approvals)
            private_signins = await asyncio.to_thread(apps.list_private_signin_approvals)
            native_owner_signins = await asyncio.to_thread(apps.list_native_owner_approvals)
        except DomainError:
            raise HTTPException(503, "Browser approval inbox unavailable") from None
        return JSONResponse(
            {
                "workspaceId": str(server.workspace_id),
                "items": rows,
                "standing": standing,
                "privateSignIns": private_signins,
                "nativeOwnerSignIns": native_owner_signins,
            },
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/xpra/native-owner-approvals")
    async def native_owner_approvals(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if (
            apps is None
            or request.query_params
            or len(request.headers.getlist("authorization")) != 1
        ):
            raise HTTPException(503, "Native owner approval inbox unavailable")
        try:
            rows = await asyncio.to_thread(apps.list_native_owner_approvals)
        except DomainError:
            raise HTTPException(503, "Native owner approval inbox unavailable") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "items": rows},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/native-owner-approvals/prepare")
    async def native_owner_prepare(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        from potbot.domain.auth import WorkspaceContext
        from potbot.tools.browser_approval_proof import (
            native_owner_preparation,
            verify_native_owner_preparation,
        )

        await run_in_threadpool(authenticate, authorization)
        if (
            apps is None
            or browser_approval_key is None
            or request.query_params
            or request.headers.get("origin") not in allowed_origins
            or not re.fullmatch(
                r"http://(?:localhost|127\.0\.0\.1):[0-9]{1,5}", request.headers.get("origin", "")
            )
            or any(
                len(request.headers.getlist(k)) != 1
                for k in (
                    "authorization",
                    "origin",
                    "x-potbot-approval-time",
                    "x-potbot-approval-proof",
                    "content-type",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
        ):
            raise HTTPException(403, "Explicit native owner setup proof required")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 4096:
                raise HTTPException(413, "Native owner setup too large")

        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError()
            return dict(pairs)

        try:
            row = json.loads(body, object_pairs_hook=unique)
            actor = WorkspaceContext(server.workspace_id, apps.principal_id)
            issued = int(request.headers["x-potbot-approval-time"])
            proof = request.headers["x-potbot-approval-proof"]
            verify_native_owner_preparation(browser_approval_key, actor, row, issued, proof)
            scope, url = native_owner_preparation(actor, row)
        except (ValueError, TypeError, KeyError, DomainError):
            raise HTTPException(403, "Native owner preparation proof invalid") from None
        try:
            result = await asyncio.to_thread(
                apps.prepare_native_owner_approval, scope, url, issued=issued, proof=proof
            )
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, DomainError):
            raise HTTPException(
                409, "Native owner preparation rejected or indeterminate; do not replay"
            ) from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/native-owner-approvals/{approval_id}")
    async def native_owner_approval_decide(
        approval_id: str, request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        from potbot.domain.auth import WorkspaceContext
        from potbot.tools.browser_approval_proof import verify_native_owner_approval

        await run_in_threadpool(authenticate, authorization)
        if (
            apps is None
            or browser_approval_key is None
            or request.query_params
            or request.headers.get("origin") not in allowed_origins
            or not all(
                len(request.headers.getlist(k)) == 1
                for k in (
                    "authorization",
                    "origin",
                    "x-potbot-approval-time",
                    "x-potbot-approval-proof",
                    "content-type",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
            or not re.fullmatch(r"[a-f0-9]{32}", approval_id)
        ):
            raise HTTPException(403, "Explicit native owner approval required")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                raise HTTPException(413, "Native owner approval too large")

        def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
            if len({k for k, _ in items}) != len(items):
                raise ValueError()
            return dict(items)

        try:
            data = json.loads(body, object_pairs_hook=unique)
            if (
                not isinstance(data, dict)
                or set(data) != {"decision", "revision", "scopeSha256", "confirm"}
                or data["confirm"] is not True
            ):
                raise ValueError()
            identity = WorkspaceContext(server.workspace_id, apps.principal_id)
            verify_native_owner_approval(
                browser_approval_key,
                identity,
                approval_id,
                data["revision"],
                data["scopeSha256"],
                data["decision"],
                int(request.headers["x-potbot-approval-time"]),
                request.headers["x-potbot-approval-proof"],
            )
        except (ValueError, TypeError, DomainError):
            raise HTTPException(403, "Native owner approval proof invalid") from None
        try:
            result = await asyncio.to_thread(
                apps.decide_native_owner_approval,
                approval_id,
                data["revision"],
                data["scopeSha256"],
                data["decision"],
                issued=int(request.headers["x-potbot-approval-time"]),
                proof=request.headers["x-potbot-approval-proof"],
            )
        except (ValueError, TypeError, RuntimeError, OSError, DomainError):
            raise HTTPException(
                409, "Native owner approval stale or indeterminate; refresh"
            ) from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/browser-approvals/{approval_id}")
    async def browser_approval_decide(
        approval_id: str, request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if (
            apps is None
            or browser_approval_key is None
            or request.query_params
            or request.headers.get("origin") not in allowed_origins
            or not all(
                len(request.headers.getlist(k)) == 1
                for k in (
                    "authorization",
                    "origin",
                    "x-potbot-approval-time",
                    "x-potbot-approval-proof",
                    "content-type",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
            or not re.fullmatch(r"[a-f0-9]{32}", approval_id)
        ):
            raise HTTPException(403, "Explicit operator approval required")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                raise HTTPException(413, "Browser approval decision too large")

        def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
            if len({k for k, _ in items}) != len(items):
                raise ValueError()
            return dict(items)

        try:
            data = json.loads(body, object_pairs_hook=unique)
            if (
                not isinstance(data, dict)
                or set(data) != {"decision", "revision", "confirm"}
                or data["confirm"] is not True
                or type(data["revision"]) is not int
                or data["decision"]
                not in (
                    "approve",
                    "approve_always",
                    "decline",
                    "revoke",
                    "signin_approve",
                    "signin_decline",
                    "signin_revoke",
                    "signin_open",
                )
            ):
                raise ValueError()
            from potbot.tools.browser_approval_proof import verify_browser_approval

            try:
                verify_browser_approval(
                    browser_approval_key,
                    server.workspace_id,
                    approval_id,
                    data["revision"],
                    data["decision"],
                    int(request.headers["x-potbot-approval-time"]),
                    request.headers["x-potbot-approval-proof"],
                )
            except (ValueError, DomainError):
                raise HTTPException(403, "Host approval proof invalid") from None
            if data["decision"] == "signin_open":
                if agent_streams is None:
                    raise ValueError("private agent stream unavailable")
                result = await asyncio.to_thread(
                    apps.private_signin_approvals.open_private_window,
                    approval_id,
                    data["revision"],
                    agent_streams,
                )
            else:
                result = await asyncio.to_thread(
                    apps.decide_browser_approval, approval_id, data["revision"], data["decision"]
                )
        except (ValueError, TypeError, RuntimeError, OSError, DomainError):
            raise HTTPException(409, "Browser approval rejected, stale or indeterminate") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    from potbot.tools.live_private_signin import LivePrivateSignInPreparation
    from potbot.tools.managed_agent_displays import enroll_live_test_agent

    live_signin = (
        LivePrivateSignInPreparation(
            apps,
            enroll_agent=enroll_live_test_agent
            if os.environ.get("POTBOT_MANAGED_WSL_XPRA") == "1"
            else None,
        )
        if apps is not None
        else None
    )

    @app.post("/v1/xpra/private-signin/prepare")
    async def prepare_private_signin(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        if (
            live_signin is None
            or browser_approval_key is None
            or request.query_params
            or request.headers.get("origin") not in allowed_origins
            or any(
                len(request.headers.getlist(k)) != 1
                for k in (
                    "authorization",
                    "origin",
                    "x-potbot-approval-time",
                    "x-potbot-approval-proof",
                    "content-type",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
        ):
            raise HTTPException(403, "Explicit operator setup required")
        await run_in_threadpool(authenticate, authorization)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 4096:
                raise HTTPException(413, "Private browser setup too large")

        def unique(items):
            if len({k for k, _ in items}) != len(items):
                raise ValueError()
            return dict(items)

        try:
            command = json.loads(body, object_pairs_hook=unique)
            from potbot.tools.browser_approval_proof import verify_private_signin_preparation

            try:
                verify_private_signin_preparation(
                    browser_approval_key,
                    server.workspace_id,
                    command,
                    int(request.headers["x-potbot-approval-time"]),
                    request.headers["x-potbot-approval-proof"],
                )
            except (ValueError, DomainError):
                raise HTTPException(403, "Host private sign-in preparation proof invalid") from None
            result = await asyncio.to_thread(live_signin.prepare, command)
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, DomainError):
            raise HTTPException(
                409, "Private browser preparation rejected or indeterminate; do not replay"
            ) from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    # Setup is a distinct human/operator control-plane action, never a Cog
    # available to a reasoning model. Allocation permits one exact navigation.
    home_setup_lock = threading.RLock()
    home_setup: dict[str, tuple[UUID, str, str, bool]] = {}

    @app.post("/v1/xpra/home-browser/prepare")
    async def prepare_home_browser(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        if len(request.headers.getlist("authorization")) != 1:
            raise HTTPException(401, "Xpra service authentication required")
        await run_in_threadpool(authenticate, authorization)
        if len(request.headers.getlist("x-potbot-setup-token")) != 1:
            raise HTTPException(403, "Operator setup permission required")
        if apps is None or home_browser_authorize is None or request.query_params:
            raise HTTPException(503, "Home browser setup unavailable")
        try:
            await asyncio.to_thread(
                home_browser_authorize, request.headers.get("x-potbot-setup-token")
            )
        except DomainError:
            raise HTTPException(403, "Operator setup permission required") from None
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2048:
                raise HTTPException(413, "Home browser setup too large")

        def allocate() -> dict[str, Any]:
            from potbot.tools.home_browser_bridge import public_url

            def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                row: dict[str, Any] = {}
                for key, value in pairs:
                    if key in row:
                        raise ValueError()
                    row[key] = value
                return row

            record = json.loads(body, object_pairs_hook=unique)
            if (
                not isinstance(record, dict)
                or set(record)
                != {
                    "confirm",
                    "grant_id",
                    "workspace_id",
                    "principal_id",
                    "agent_id",
                    "expected_display_url",
                }
                or record["confirm"] is not True
                or record["workspace_id"] != str(server.workspace_id)
                or record["principal_id"] != str(apps.principal_id)
            ):
                raise ValueError()
            grant, agent = UUID(record["grant_id"]), UUID(record["agent_id"])
            if str(grant) != record["grant_id"] or str(agent) != record["agent_id"]:
                raise ValueError()
            expected = public_url(record["expected_display_url"])
            with home_setup_lock:
                if str(grant) in home_setup or len(home_setup) >= 128:
                    raise ValueError()
                # Consumed before launch; never replay a possibly started session.
                home_setup[str(grant)] = (agent, "", expected, True)
            session = None
            try:
                launched = apps.start("controlled-browser", agent_id=agent)
                session = launched["id"]
                if launched.get("state") != "running":
                    raise ValueError()
                reserved = apps.agent_browser_reservation(agent, session, ttl_seconds=300)
                with home_setup_lock:
                    home_setup[str(grant)] = (agent, session, expected, False)
                return {
                    "session_id": session,
                    "lease_token": reserved["token"],
                    "expires_unix": int(time.time()) + 270,
                }
            except Exception:
                if session is not None:
                    try:
                        apps.fence_browser(session)
                    except Exception:
                        pass
                raise

        try:
            result = await asyncio.to_thread(allocate)
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, DomainError):
            raise HTTPException(409, "Home browser preparation rejected or indeterminate") from None
        return JSONResponse(
            {"workspace_id": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/home-browser")
    async def home_browser(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        """Private graph bridge; existing Xpra service bearer AND agent lease required."""
        if len(request.headers.getlist("authorization")) != 1:
            raise HTTPException(401, "Xpra service authentication required")
        await run_in_threadpool(authenticate, authorization)
        if apps is None or request.query_params:
            raise HTTPException(503, "Home browser unavailable")
        lease = request.headers.get("x-potbot-browser-lease")
        if (
            len(request.headers.getlist("x-potbot-browser-lease")) != 1
            or not lease
            or not 32 <= len(lease) <= 128
        ):
            raise HTTPException(403, "Home browser reservation required")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2048:
                raise HTTPException(413, "Home browser request too large")
        try:
            from potbot.tools.browser_cog_contracts import SESSION_ID
            from potbot.tools.home_browser_bridge import observe_public, public_url

            def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                result: dict[str, Any] = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError()
                    result[key] = value
                return result

            data = json.loads(body, object_pairs_hook=unique)
            if not isinstance(data, dict) or set(data) != {
                "workspace_id",
                "principal_id",
                "agent_id",
                "session_id",
                "operation",
                "expected_display_url",
                "expected_title",
                "grant_id",
            }:
                raise ValueError()
            agent, session = UUID(data["agent_id"]), data["session_id"]
            if (
                data["workspace_id"] != str(server.workspace_id)
                or data["principal_id"] != str(apps.principal_id)
                or str(agent) != data["agent_id"]
                or not isinstance(session, str)
                or not SESSION_ID.fullmatch(session)
            ):
                raise ValueError()
            expected = public_url(data["expected_display_url"])
            if data["operation"] == "observe":
                result = await asyncio.to_thread(
                    observe_public,
                    apps,
                    agent_id=agent,
                    session=session,
                    lease=lease,
                    expected=expected,
                    expected_title=data["expected_title"],
                )
            elif data["operation"] == "navigate":
                if (
                    home_browser_authorize is None
                    or len(request.headers.getlist("x-potbot-setup-token")) != 1
                ):
                    raise ValueError()
                await asyncio.to_thread(
                    home_browser_authorize, request.headers.get("x-potbot-setup-token")
                )
                grant_id = data["grant_id"]
                if not isinstance(grant_id, str):
                    raise ValueError()
                with home_setup_lock:
                    if home_setup.get(grant_id) != (agent, session, expected, False):
                        raise ValueError()
                    home_setup[grant_id] = (agent, session, expected, True)
                try:
                    raw = await asyncio.to_thread(
                        apps.browser_command,
                        session,
                        {"op": "navigate", "url": expected},
                        lease_token=lease,
                        actor_agent_id=agent,
                    )
                    if not isinstance(raw, dict) or not isinstance(raw.get("url"), str):
                        raise ValueError()
                    result = {
                        "navigation_returned": True,
                        "display_url_matches": raw["url"] == expected,
                    }
                except Exception:
                    try:
                        await asyncio.to_thread(
                            apps.fence_reserved_agent_browser, agent, session, lease
                        )
                    except Exception:
                        pass
                    raise
            elif data["operation"] == "probe":
                await asyncio.to_thread(apps.probe_reserved_agent_browser, agent, session, lease)
                result = {"available": True}
            elif data["operation"] == "fence":
                await asyncio.to_thread(apps.fence_reserved_agent_browser, agent, session, lease)
                result = {"fenced": True}
            else:
                raise ValueError()
        except (ValueError, TypeError, OSError, RuntimeError, DomainError):
            raise HTTPException(409, "Home browser rejected or indeterminate") from None
        return JSONResponse(
            {"workspace_id": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/apps/{session_id}/browser")
    async def browser_command(
        session_id: str, request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if apps is None:
            raise HTTPException(503, "qualified browser launcher not configured")
        if int(request.headers.get("content-length", "0") or "0") > 4096:
            raise HTTPException(413, "browser request too large")
        body = await request.body()
        if len(body) > 4096:
            raise HTTPException(413, "browser request too large")
        try:
            data = json.loads(body)
            from potbot.tools.xpra_browser_worker import validate_command

            validate_command(data)
        except (ValueError, TypeError, UnicodeError):
            raise HTTPException(409, "unapproved browser operation") from None
        try:
            lease_token = request.headers.get("x-potbot-browser-lease")
            result = await run_in_threadpool(
                apps.browser_command,
                session_id,
                data,
                **({"lease_token": lease_token} if lease_token is not None else {}),
            )
        except (ValueError, RuntimeError, DomainError, OSError):
            # The operation may have completed just before a disconnect.
            # Do not retry state-changing commands automatically.
            raise HTTPException(409, "browser command rejected or indeterminate") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "result": result},
            headers={"Cache-Control": "private, no-store"},
        )

    @app.post("/v1/xpra/apps/{session_id}/{operation}")
    def app_operation(
        session_id: str, operation: str, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        authenticate(authorization)
        if apps is None:
            raise HTTPException(503, "qualified application launcher not configured")
        if operation not in {"attach", "detach", "terminate"}:
            raise HTTPException(404, "unknown application operation")
        try:
            result = getattr(apps, operation)(session_id)
        except (ValueError, RuntimeError, DomainError, OSError):
            raise HTTPException(404, "application session unavailable") from None
        return JSONResponse(
            {"workspaceId": str(server.workspace_id), "session": result},
            headers={"Cache-Control": "private, no-store"},
        )

    # S41: these endpoints never expose agent browser RPC or session tokens.
    @app.get("/v1/xpra/agent-sessions")
    def agent_xpra_inventory(authorization: str | None = Header(default=None)) -> JSONResponse:
        authenticate(authorization)
        if agent_streams is None:
            result = {"workspaceId": str(server.workspace_id), "viewOnly": True, "sessions": []}
        else:
            try:
                result = agent_streams.inventory()
            except (OSError, RuntimeError, DomainError):
                raise HTTPException(503, "agent display inventory unavailable") from None
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})

    @app.post("/v1/xpra/agent-sessions/{agent_id}/{session_id}/ticket")
    async def agent_xpra_ticket(
        agent_id: str,
        session_id: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if agent_streams is None:
            raise HTTPException(503, "agent stream admission is not enabled")
        # Refuse arbitrary request bodies and hidden control parameters.
        if request.query_params:
            raise HTTPException(400, "agent stream tickets accept no query parameters")
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(400, "agent stream tickets accept no request payload")
        try:
            agent_uuid = UUID(agent_id)
            if str(agent_uuid) != agent_id:
                raise ValueError()
            result = await run_in_threadpool(agent_streams.issue, agent_uuid, session_id)
        except (ValueError, RuntimeError, DomainError, OSError):
            raise HTTPException(404, "agent browser is unavailable") from None
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})

    @app.post("/v1/xpra/private-signin/input")
    async def private_signin_input(
        request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        if (
            agent_streams is None
            or request.query_params
            or request.headers.get("origin") not in allowed_origins
            or any(
                len(request.headers.getlist(k)) != 1
                for k in ("authorization", "origin", "x-potbot-private-input", "content-type")
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
        ):
            raise HTTPException(403, "Private operator input required")
        await run_in_threadpool(authenticate, authorization)
        if operator_fence is not None and not await run_in_threadpool(operator_fence.healthy):
            raise HTTPException(403, "Private operator unavailable")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2048:
                raise HTTPException(413, "Private input too large")

        def unique(items):
            if len({k for k, _ in items}) != len(items):
                raise ValueError()
            return dict(items)

        try:
            event = json.loads(body, object_pairs_hook=unique)
            result = await asyncio.to_thread(
                agent_streams.private_input,
                request.headers["x-potbot-private-input"],
                event,
            )
            if result != {"status": "sent"}:
                raise ValueError("Private input receipt invalid")
        except (ValueError, TypeError, RuntimeError, OSError, DomainError):
            raise HTTPException(
                409, "Private input unavailable or indeterminate; do not replay"
            ) from None
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})

    from potbot.tools.native_owner_viewer_routes import register_native_owner_viewer_routes

    register_native_owner_viewer_routes(
        app,
        authority=getattr(apps, "native_owner_viewers", None),
        authenticate=authenticate,
        allowed_origins=allowed_origins,
        approval_key=browser_approval_key,
        operator_healthy=lambda: operator_fence is None or operator_fence.healthy(),
    )

    @app.websocket("/v1/xpra/agent/ws")
    async def agent_xpra_websocket(ws: WebSocket) -> None:
        # S42: only an exact single agent-stream ticket is admitted.
        if (
            len(ws.query_params.multi_items()) != 1
            or ws.query_params.multi_items()[0][0] != "ticket"
        ):
            await ws.close(code=4403)
            return
        if (
            ws.headers.get("origin") not in allowed_origins
            or agent_streams is None
            or (operator_fence is not None and not await run_in_threadpool(operator_fence.healthy))
        ):
            await ws.close(code=4403)
            return
        ticket = None
        upstream = None
        tasks: list[asyncio.Task[Any]] = []
        try:
            ticket = await run_in_threadpool(
                agent_streams.consume, ws.query_params.get("ticket", "")
            )
            upstream = await websockets.unix_connect(
                str(ticket.socket),
                uri="ws://localhost/",
                subprotocols=["binary"],
                open_timeout=5,
                max_size=8 * 1024 * 1024,
                max_queue=4,
                compression=None,
            )
            if not await run_in_threadpool(agent_streams.still_live, ticket):
                return
            await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)
            await run_in_threadpool(agent_streams.activate_input, ticket)

            async def native_to_agent() -> None:
                while True:
                    message = await ws.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    data = message.get("bytes")
                    if not isinstance(data, bytes) or len(data) > 8 * 1024 * 1024:
                        return
                    if ticket.owner_control and not await asyncio.to_thread(
                        agent_streams.still_live, ticket
                    ):
                        return
                    await upstream.send(data)

            async def agent_to_native() -> None:
                async for packet in upstream:
                    if not isinstance(packet, bytes) or len(packet) > 8 * 1024 * 1024:
                        return
                    await ws.send_bytes(packet)

            async def check_owner() -> None:
                while True:
                    await asyncio.sleep(0.25)
                    if operator_fence is not None and not await asyncio.to_thread(
                        operator_fence.healthy
                    ):
                        return
                    if not await asyncio.to_thread(agent_streams.still_live, ticket):
                        return

            tasks = [
                asyncio.create_task(native_to_agent()),
                asyncio.create_task(agent_to_native()),
                asyncio.create_task(check_owner()),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (
            WebSocketDisconnect,
            OSError,
            RuntimeError,
            TimeoutError,
            DomainError,
            InvalidHandshake,
        ):
            pass
        finally:
            if ticket is not None:
                agent_streams.disable_input(ticket)
            # All frame pumps must finish before either socket is acknowledged
            # closed. Failure to prove closure leaves the viewer fence intact.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            upstream_closed = upstream is None
            if upstream is not None:
                try:
                    await upstream.close()
                    await upstream.wait_closed()
                    upstream_closed = True
                except (OSError, RuntimeError, TimeoutError):
                    pass
            downstream_closed = ws.client_state == WebSocketState.DISCONNECTED
            if not downstream_closed:
                try:
                    await ws.close(code=4403)
                    downstream_closed = True
                except (WebSocketDisconnect, RuntimeError):
                    downstream_closed = ws.client_state == WebSocketState.DISCONNECTED
            if ticket is not None and upstream_closed and downstream_closed:
                await run_in_threadpool(agent_streams.release, ticket)

    @app.websocket("/v1/xpra/ws")
    async def websocket_bridge(ws: WebSocket) -> None:
        if ws.headers.get("origin") not in allowed_origins:
            await ws.close(code=4403)
            return
        if operator_fence is not None and not await run_in_threadpool(operator_fence.healthy):
            await ws.close(code=1013)
            return
        if not await run_in_threadpool(server.consume_ticket, ws.query_params.get("ticket", "")):
            await ws.close(code=4403)
            return
        try:
            unix_socket = await run_in_threadpool(lambda: str(server.xpra_protocol_socket))
            upstream = await websockets.unix_connect(
                unix_socket,
                uri="ws://localhost/",
                subprotocols=["binary"],
                open_timeout=5,
                max_size=8 * 1024 * 1024,
                max_queue=4,
                compression=None,
            )
        except (OSError, RuntimeError, TimeoutError, InvalidHandshake):
            await ws.close(code=1011)
            return
        await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)

        async def browser_to_xpra() -> None:
            while True:
                incoming = await ws.receive()
                if incoming["type"] == "websocket.disconnect":
                    break
                blob = incoming.get("bytes")
                if not isinstance(blob, bytes) or len(blob) > 8 * 1024 * 1024:
                    break
                await upstream.send(blob)

        async def xpra_to_browser() -> None:
            async for packet in upstream:
                if not isinstance(packet, bytes) or len(packet) > 8 * 1024 * 1024:
                    break
                await ws.send_bytes(packet)

        try:
            tasks = [asyncio.create_task(browser_to_xpra()), asyncio.create_task(xpra_to_browser())]
            if operator_fence is not None:

                async def watch_owner() -> None:
                    # An established WebSocket is not an indefinite Xpra grant.
                    # On operator loss or epoch change, stop forwarding immediately.
                    while True:
                        await asyncio.sleep(0.25)
                        if not await asyncio.to_thread(operator_fence.healthy):
                            return

                tasks.append(asyncio.create_task(watch_owner()))
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.exception()  # consume task exceptions
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            await upstream.close()
            try:
                await ws.close()
            except (WebSocketDisconnect, RuntimeError):
                pass

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", type=UUID, required=True)
    parser.add_argument("--sandbox-root", type=Path, required=True)
    parser.add_argument("--display", type=int)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--xpra-binary", default="xpra")
    parser.add_argument(
        "--browser-origin", action="append", required=True, help="exact trusted origin; repeatable"
    )
    parser.add_argument(
        "--apps-policy",
        type=Path,
        default=None,
        help="private operator-owned app recipes and pinned runtime; disabled by default",
    )
    args = parser.parse_args(argv)
    token = os.environ.get("POTBOT_XPRA_BRIDGE_TOKEN", "")
    readonly = False
    if args.apps_policy is not None:
        from potbot.tools.browser_operator_policy import server_readonly_required

        readonly = server_readonly_required(args.apps_policy)
    server = WorkspaceXServer(
        args.workspace_id,
        args.sandbox_root,
        display=args.display,
        xpra_executable=args.xpra_binary,
        readonly_mode=readonly,
    )
    import uvicorn

    apps = None
    operator_fence = None
    closed = False
    http_server: uvicorn.Server

    def retire_fenced_bridge() -> None:
        # Exit only after the owner-loss guard has fenced apps and stopped the display.
        # The existing supervisor can then start a new, independently admitted bridge.
        http_server.should_exit = True

    def stop_owned() -> None:
        nonlocal closed
        if closed:
            return
        closed = True
        try:
            if operator_fence is not None:
                operator_fence.close()
        finally:
            try:
                if apps is not None:
                    apps.shutdown()
            finally:
                server.stop()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            # Uvicorn can re-raise SIGTERM after ASGI shutdown. Close the owned
            # display and archive its logs before that signal is delivered.
            stop_owned()

    try:
        # Qualify the pinned runtime and owner before opening the display.
        if args.apps_policy is not None:
            from potbot.tools.xpra_app_sessions import load_operator_application_policy

            apps = load_operator_application_policy(args.apps_policy, server)
            attachment = apps.backend.backend.operator_attachment
            if attachment is not None:
                operator_fence = XpraOperatorFence(
                    attachment=attachment,
                    display=server,
                    applications=apps,
                    on_fenced=retire_fenced_bridge,
                )
        elif os.environ.get("POTBOT_OPERATOR_REQUIRED") == "1":
            raise XpraBridgeError("managed Xpra requires a pinned applications policy")
        from potbot.api.ui_api_setup import ApiSetupCredentials
        from potbot.service_credentials import ServiceCredentials

        def authorize_home_setup(presented: str | None) -> None:
            ApiSetupCredentials(ServiceCredentials()).authorize_setup(presented)

        app = create_app(
            server,
            token,
            tuple(args.browser_origin),
            apps,
            operator_fence,
            lifespan=lifespan,
            home_browser_authorize=authorize_home_setup,
            browser_approval_key=os.environ.get("POTBOT_XPRA_APPROVAL_KEY"),
        )
        http_server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=args.port,
                access_log=False,
                timeout_graceful_shutdown=10,
            )
        )
        if operator_fence is not None:
            operator_fence.start()
        server.start()
        if operator_fence is not None:
            operator_fence.display_started()
            operator_fence.require_healthy()
        print(
            json.dumps(
                {
                    "workspaceId": str(server.workspace_id),
                    "display": server.display,
                    "transport": "xpra-native-binary",
                    "screenShared": False,
                }
            ),
            flush=True,
        )
        http_server.run()
    finally:
        stop_owned()
    return 1 if operator_fence is not None and operator_fence.fenced else 0


if __name__ == "__main__":
    raise SystemExit(main())
