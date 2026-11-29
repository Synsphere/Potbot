"""A scoped preview adapter over the existing CLI/native planning service."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from potbot.api.live_controls import body
from potbot.domain.auth import WorkspaceContext
from potbot.persistence.database import Database
from potbot.tools.remote_planning import scoped_preview


def register_remote_planning_routes(
    app: FastAPI,
    database: Database,
    actor: Callable[..., WorkspaceContext],
    headers: dict[str, str],
) -> None:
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
