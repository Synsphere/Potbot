"""Operator-only preparation of a one-use Home browser evidence grant."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import JSONResponse
from potbot.controller.home_browser_evidence import HomeBrowserGrantLoader
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from starlette.concurrency import run_in_threadpool

if TYPE_CHECKING:
    from fastapi import FastAPI


def register_home_browser_setup(
    app: FastAPI,
    loader: HomeBrowserGrantLoader,
    authenticate: Callable[[str | None], WorkspaceContext],
    authorize_setup: Callable[[str | None], None],
    allowed_origins: tuple[str, ...],
) -> None:
    @app.post("/v1/ui/home-browser/prepare")
    async def prepare(request: Request) -> JSONResponse:
        if (
            request.query_params
            or request.headers.get("origin") not in allowed_origins
            or any(
                len(request.headers.getlist(key)) != 1
                for key in (
                    "authorization",
                    "origin",
                    "x-potbot-expected-principal",
                    "x-potbot-setup-token",
                    "content-type",
                )
            )
            or request.headers.get("content-type", "").split(";")[0].strip() != "application/json"
        ):
            raise ScopeDeniedError("Home browser setup requires explicit operator authorization")
        actor = authenticate(request.headers.get("authorization"))
        if actor != loader.actor or request.headers.get("x-potbot-expected-principal") != str(
            actor.principal_id
        ):
            raise ScopeDeniedError("Home browser setup owner differs")
        token = request.headers.get("x-potbot-setup-token")
        assert token is not None
        await run_in_threadpool(authorize_setup, token)
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > (16384 if loader.public_test_policy is not None else 4096):
                raise InvalidInputError("Home browser setup request is unbounded")

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError()
                result[key] = value
            return result

        try:
            command = json.loads(content, object_pairs_hook=unique)
            if not isinstance(command, dict) or (
                "public_test_scope" not in command and len(content) > 4096
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise InvalidInputError("Home browser setup request is invalid") from None
        result = await run_in_threadpool(loader.prepare, actor, command, token, authorize_setup)
        return JSONResponse(
            result,
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )
