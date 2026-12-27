"""Exact owner-only ticket and binary relay, never an agent viewer endpoint."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketDisconnect, WebSocketState

from potbot.domain.errors import DomainError
from potbot.tools.browser_approval_proof import verify_native_owner_viewer
from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorClient
from potbot.tools.native_owner_viewer import NativeOwnerViewerAuthority

_LIMIT = 8 * 1024**2


def register_native_owner_viewer_routes(
    app: FastAPI,
    *,
    authority: NativeOwnerViewerAuthority | NativeOwnerOperatorClient | None,
    authenticate: Callable[[str | None], None],
    allowed_origins: frozenset[str],
    approval_key: str | None,
    operator_healthy: Callable[[], bool],
) -> None:
    def local_origin(origin: str | None) -> bool:
        if origin is None or origin not in allowed_origins:
            return False
        parsed = urlsplit(origin)
        return (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and parsed.username is None
            and parsed.password is None
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )

    @app.post("/v1/xpra/native-owner-viewers/{approval_id}")
    async def ticket(
        approval_id: str, request: Request, authorization: str | None = Header(default=None)
    ) -> JSONResponse:
        await run_in_threadpool(authenticate, authorization)
        if (
            authority is None
            or approval_key is None
            or request.query_params
            or not local_origin(request.headers.get("origin"))
            or not await run_in_threadpool(operator_healthy)
            or not re.fullmatch(r"[a-f0-9]{32}", approval_id)
            or any(
                len(request.headers.getlist(key)) != 1
                for key in (
                    "authorization",
                    "origin",
                    "content-type",
                    "x-potbot-viewer-time",
                    "x-potbot-viewer-nonce",
                    "x-potbot-viewer-proof",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
        ):
            raise HTTPException(403, "Native owner viewer unavailable")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                raise HTTPException(413, "Native owner viewer request too large")

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            if len({key for key, _ in pairs}) != len(pairs):
                raise ValueError()
            return dict(pairs)

        try:
            data = json.loads(body, object_pairs_hook=unique)
            if (
                type(data) is not dict
                or set(data) != {"decision", "revision", "scopeSha256", "confirm"}
                or data["decision"] != "open-native-owner"
                or data["confirm"] is not True
            ):
                raise ValueError()
            nonce = request.headers["x-potbot-viewer-nonce"]
            verify_native_owner_viewer(
                approval_key,
                authority.owner,
                approval_id,
                data["revision"],
                data["scopeSha256"],
                nonce,
                int(request.headers["x-potbot-viewer-time"]),
                request.headers["x-potbot-viewer-proof"],
            )
        except (TypeError, ValueError, DomainError):
            raise HTTPException(403, "Native owner viewer proof invalid") from None
        try:
            result = await run_in_threadpool(
                authority.issue,
                authority.owner,
                approval_id,
                data["revision"],
                data["scopeSha256"],
                nonce,
                **(
                    {
                        "issued": int(request.headers["x-potbot-viewer-time"]),
                        "proof": request.headers["x-potbot-viewer-proof"],
                    }
                    if isinstance(authority, NativeOwnerOperatorClient)
                    else {}
                ),
            )
        except (TypeError, ValueError, DomainError, OSError, RuntimeError):
            raise HTTPException(409, "Native owner viewer unavailable; do not replay") from None
        return JSONResponse(result, headers={"Cache-Control": "private, no-store"})

    @app.websocket("/v1/xpra/native-owner/ws")
    async def relay(ws: WebSocket) -> None:
        if (
            authority is None
            or not local_origin(ws.headers.get("origin"))
            or len(ws.headers.getlist("origin")) != 1
            or len(ws.query_params.multi_items()) != 1
            or ws.query_params.multi_items()[0][0] != "ticket"
            or ws.scope.get("subprotocols") != ["binary"]
            or not await run_in_threadpool(operator_healthy)
        ):
            await ws.close(code=4403)
            return
        binding = None
        writer = None
        tasks: list[asyncio.Task[Any]] = []
        try:
            binding = await run_in_threadpool(authority.consume, ws.query_params["ticket"])
            # The admitted endpoint is raw native Xpra on AF_UNIX, not HTTP,
            # HTML5 or an intercepted website. WebSocket binary chunks are
            # conveyed as an opaque byte stream; never decode or log frames.
            binding.connection.setblocking(False)
            reader, stream_writer = await asyncio.open_connection(sock=binding.connection)
            writer = stream_writer
            active_binding = binding
            if not await run_in_threadpool(authority.still_live, binding):
                return
            await ws.accept(subprotocol="binary")

            async def alive() -> bool:
                return bool(
                    await asyncio.to_thread(operator_healthy)
                    and await asyncio.to_thread(authority.still_live, active_binding)
                )

            async def input_bytes() -> None:
                while True:
                    value = await ws.receive()
                    if value["type"] == "websocket.disconnect":
                        return
                    packet = value.get("bytes")
                    if not isinstance(packet, bytes) or len(packet) > _LIMIT or not await alive():
                        return
                    stream_writer.write(packet)
                    await stream_writer.drain()

            async def output_bytes() -> None:
                while True:
                    packet = await reader.read(64 * 1024)
                    if not packet or not await alive():
                        return
                    await ws.send_bytes(packet)

            async def monitor() -> None:
                while await alive():
                    await asyncio.sleep(0.25)

            tasks = [asyncio.create_task(fn()) for fn in (input_bytes, output_bytes, monitor)]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (WebSocketDisconnect, OSError, RuntimeError, ValueError, TimeoutError, DomainError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if writer is not None:
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=3)
                except (OSError, RuntimeError, TimeoutError):
                    pass
            if binding is not None:
                try:
                    await run_in_threadpool(authority.release, binding)
                except (DomainError, OSError, RuntimeError):
                    pass
            if ws.client_state != WebSocketState.DISCONNECTED:
                try:
                    await ws.close(code=4403)
                except (RuntimeError, WebSocketDisconnect):
                    pass
