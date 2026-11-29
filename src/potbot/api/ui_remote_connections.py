"""Native Connect controls behind the existing owner, origin and setup boundary."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from potbot.api.live_controls import body
from potbot.controller.remote_connections import RemoteConnections
from potbot.controller.remote_use import RemoteUse
from potbot.domain.auth import WorkspaceContext
from potbot.domain.remote_use import run_review
from potbot.persistence.database import Database


def register_remote_connection_routes(
    app: FastAPI,
    database: Database,
    actor: Callable[..., WorkspaceContext],
    headers: dict[str, str],
) -> None:
    from potbot.api.ui_remote_applications import register_remote_application_routes

    register_remote_application_routes(app, database, actor, headers)
    operations = RemoteConnections(database)
    use = RemoteUse(database)

    @app.get("/v1/ui/swarm/connections/requests")
    async def requests(request: Request) -> JSONResponse:
        return JSONResponse(
            await run_in_threadpool(operations.list, actor(request)), headers=headers
        )

    @app.get("/v1/ui/swarm/connections/requests/{request_id}")
    async def progress(request: Request, request_id: str) -> JSONResponse:
        return JSONResponse(
            await run_in_threadpool(operations.read, actor(request), request_id), headers=headers
        )

    @app.post("/v1/ui/swarm/connections/requests", status_code=202)
    async def connect(request: Request) -> JSONResponse:
        context = actor(request, mutate=True)
        selected = await body(request, 4096)
        result = await run_in_threadpool(
            operations.request, context, selected, request.headers["x-potbot-setup-token"]
        )
        return JSONResponse(result, status_code=202, headers=headers)

    @app.get("/v1/ui/swarm/connections/requests/{request_id}/use")
    async def inventory(request: Request, request_id: str) -> JSONResponse:
        return JSONResponse(
            await run_in_threadpool(use.read, actor(request), request_id), headers=headers
        )

    @app.post("/v1/ui/swarm/connections/requests/{request_id}/runs", status_code=202)
    async def run(request: Request, request_id: str) -> JSONResponse:
        context = actor(request, mutate=True)
        selected = run_review(await body(request, 4096))
        result = await run_in_threadpool(
            use.launch, context, request_id, selected, request.headers["x-potbot-setup-token"]
        )
        return JSONResponse(result, status_code=202, headers=headers)

    @app.post("/v1/ui/swarm/connections/requests/{request_id}/run-status")
    async def run_status(request: Request, request_id: str) -> JSONResponse:
        selected = run_review(await body(request, 4096))
        if selected["connectionRequestId"] != request_id:
            from potbot.domain.errors import ScopeDeniedError

            raise ScopeDeniedError("Retained run belongs to another connection")
        return JSONResponse(
            await run_in_threadpool(use.run_status, actor(request), selected), headers=headers
        )

    @app.post("/v1/ui/swarm/connections/requests/{request_id}/run-result")
    async def run_result(request: Request, request_id: str) -> JSONResponse:
        selected = run_review(await body(request, 4096))
        if selected["connectionRequestId"] != request_id:
            from potbot.domain.errors import ScopeDeniedError

            raise ScopeDeniedError("Retained result belongs to another connection")
        return JSONResponse(
            await run_in_threadpool(use.result, actor(request), selected), headers=headers
        )
