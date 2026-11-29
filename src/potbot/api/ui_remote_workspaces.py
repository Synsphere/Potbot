"""A scoped preview adapter over the existing CLI/native planning service."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from potbot.api.live_controls import body
from potbot.controller.remote_provisioning import RemoteProvisioning
from potbot.domain.auth import WorkspaceContext
from potbot.persistence.database import Database
from potbot.tools.remote_planning import scoped_preview


def register_remote_planning_routes(
    app: FastAPI,
    database: Database,
    actor: Callable[..., WorkspaceContext],
    headers: dict[str, str],
) -> None:
    from potbot.api.ui_remote_connections import register_remote_connection_routes

    register_remote_connection_routes(app, database, actor, headers)
    operations = RemoteProvisioning(database)

    def preview(context: WorkspaceContext, value: dict[str, object]) -> dict[str, object]:
        # Retain normal membership/RLS checks. No administrative connection,
        # setup token, node registration, remote command or SQL write is used.
        with database.transaction(context):
            pass
        return scoped_preview(context, value)

    @app.post("/v1/ui/swarm/provisioning/preview")
    async def remote_preview(request: Request) -> JSONResponse:
        context = actor(request)
        value = await body(request, 65_536)
        return JSONResponse(await run_in_threadpool(preview, context, value), headers=headers)

    @app.get("/v1/ui/swarm/provisioning/requests")
    async def remote_requests(request: Request) -> JSONResponse:
        return JSONResponse(
            await run_in_threadpool(operations.list, actor(request)), headers=headers
        )

    @app.get("/v1/ui/swarm/provisioning/requests/{request_id}")
    async def remote_progress(request: Request, request_id: str) -> JSONResponse:
        return JSONResponse(
            await run_in_threadpool(operations.read, actor(request), request_id), headers=headers
        )

    @app.post("/v1/ui/swarm/provisioning/requests", status_code=202)
    async def request_remote_operation(request: Request) -> JSONResponse:
        context = actor(request, mutate=True)
        value = await body(request, 131_072)
        result = await run_in_threadpool(
            operations.request, context, value, request.headers["x-potbot-setup-token"]
        )
        return JSONResponse(result, status_code=202, headers=headers)
