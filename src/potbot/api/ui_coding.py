"""Authenticated local Home API for workspace-scoped coding and evidence replay."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from potbot.api.ui_operation_workbench import _body, _integer, _query
from potbot.api.wire import error_response
from potbot.controller.home_coding import HomeCoding
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.operation_workbench import canonical_uuid
from potbot.tools.coding_sandbox import CodingRunnerUnavailableError

if TYPE_CHECKING:
    from fastapi import FastAPI

BASE = "/v1/ui/coding"


def register_coding_routes(
    app: FastAPI,
    service: HomeCoding,
    authenticate: Callable[[str | None], WorkspaceContext],
    allowed_origins: tuple[str, ...],
    workspace_id: UUID,
) -> None:
    def actor(request: Request, *, catalog: bool = False) -> WorkspaceContext:
        headers = request.headers
        if len(headers.getlist("authorization")) != 1 or any(
            len(headers.getlist(k)) > 1
            for k in ("origin", "x-potbot-workspace", "x-potbot-expected-principal", "content-type")
        ):
            raise ScopeDeniedError("Ambiguous coding credentials")
        c = authenticate(headers.get("authorization"))
        if (
            c.workspace_id != workspace_id
            or headers.get("x-potbot-workspace") != str(workspace_id)
            or (not catalog and headers.get("x-potbot-expected-principal") != str(c.principal_id))
            or (
                ("origin" in headers or request.method == "POST")
                and headers.get("origin") not in allowed_origins
            )
        ):
            raise ScopeDeniedError("Reopen Coding in the active workspace")
        return c

    def response(c: WorkspaceContext, value: dict[str, Any]) -> JSONResponse:
        return JSONResponse(
            {
                "schema": "potbot-coding/v1",
                "workspace": str(c.workspace_id),
                "principal": str(c.principal_id),
                **value,
            },
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Vary": "Authorization, Origin, X-Potbot-Workspace",
            },
        )

    @app.get(BASE)
    async def catalog(request: Request) -> JSONResponse:
        c = actor(request, catalog=True)
        _query(request)
        return response(c, await run_in_threadpool(service.catalog, c))

    @app.get(BASE + "/runs/{identity}")
    async def inspect(request: Request, identity: str) -> JSONResponse:
        c = actor(request)
        _query(request)
        return response(c, await run_in_threadpool(service.inspect, c, canonical_uuid(identity)))

    @app.get(BASE + "/runs/{identity}/events")
    async def events(request: Request, identity: str) -> JSONResponse:
        c = actor(request)
        q = _query(request, frozenset({"after"}))
        rows = await run_in_threadpool(
            service.events,
            c,
            canonical_uuid(identity),
            _integer(q.get("after", "0"), minimum=0, maximum=2**31 - 1),
        )
        return response(c, {"events": rows})

    @app.post(BASE + "/{action}")
    async def command(request: Request, action: str) -> JSONResponse:
        c = actor(request)
        _query(request)
        p = await _body(request)
        if p.pop("confirm", None) is not True:
            raise InvalidInputError("Confirm the coding action")
        if action == "preflight" and set(p) == {"repository", "tracked"}:
            try:
                result = await run_in_threadpool(
                    service.preflight, c, p["repository"], p["tracked"]
                )
            except CodingRunnerUnavailableError as exc:
                blocked = error_response(exc)
                blocked.body["error"]["reason_code"] = exc.reason_code
                return JSONResponse(
                    blocked.body,
                    status_code=blocked.status,
                    headers={"Cache-Control": "private, no-store"},
                )
            result = {
                k: v for k, v in result.items() if k not in {"sandbox", "directory", "distribution"}
            }
        elif action == "start":
            result = await run_in_threadpool(service.start, c, p)
        elif action in {"pause", "cancel", "resume", "answer"} and set(p) == (
            {"run", "job", "answer"} if action == "answer" else {"run", "job"}
        ):
            result = await run_in_threadpool(
                service.control,
                c,
                canonical_uuid(p["run"]),
                canonical_uuid(p["job"]),
                action,
                p.get("answer", ""),
            )
        else:
            raise InvalidInputError("Unknown coding action or fields")
        return response(c, result)
