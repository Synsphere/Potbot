"""Native application controls reuse owner, Origin and separate setup admission."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from potbot.api.live_controls import body
from potbot.controller.remote_applications import RemoteApplications
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.persistence.database import Database


def register_remote_application_routes(
    app: FastAPI,
    database: Database,
    actor: Callable[..., WorkspaceContext],
    headers: dict[str, str],
) -> None:
    applications = RemoteApplications(database)
    prefix = "/v1/ui/swarm/connections/requests/{request_id}/"

    @app.get(prefix + "applications")
    async def inventory(request: Request, request_id: str) -> JSONResponse:
        result = await run_in_threadpool(applications.read, actor(request), request_id)
        return JSONResponse(result, headers=headers)

    @app.post(prefix + "application-commands")
    async def command(request: Request, request_id: str) -> JSONResponse:
        context = actor(request, mutate=True)
        result = await run_in_threadpool(
            applications.command, context, request_id, await body(request, 4096)
        )
        return JSONResponse(result, headers=headers)

    @app.post(prefix + "application-status")
    async def status(request: Request, request_id: str) -> JSONResponse:
        result = await run_in_threadpool(
            applications.status, actor(request), request_id, await body(request, 4096)
        )
        return JSONResponse(result, headers=headers)

    async def stream(request: Request, request_id: str, operation: str) -> JSONResponse:
        context = actor(request, mutate=True)
        selected = await body(request, 4096)
        origin = request.headers["origin"]
        if operation == "open":
            if set(selected) != {"guiEpoch"}:
                raise InvalidInputError("Native viewer attachment needs the reviewed display epoch")
            result = await run_in_threadpool(
                applications.open, context, request_id, selected["guiEpoch"], origin
            )
        else:
            result = await run_in_threadpool(
                getattr(applications, operation), context, request_id, selected, origin
            )
        return JSONResponse(
            {
                "schema": "potbot.remote-application-viewer/1",
                "workspaceId": str(context.workspace_id),
                "principalId": str(context.principal_id),
                "connectionRequestId": request_id,
                "result": result,
            },
            headers=headers,
        )

    @app.post(prefix + "application-view-open")
    async def open_view(request: Request, request_id: str) -> JSONResponse:
        return await stream(request, request_id, "open")

    @app.post(prefix + "application-view-input")
    async def input_view(request: Request, request_id: str) -> JSONResponse:
        return await stream(request, request_id, "input")

    @app.post(prefix + "application-view-exchange")
    async def exchange_view(request: Request, request_id: str) -> JSONResponse:
        return await stream(request, request_id, "exchange")

    @app.post(prefix + "application-view-detach")
    async def detach_view(request: Request, request_id: str) -> JSONResponse:
        return await stream(request, request_id, "detach")
