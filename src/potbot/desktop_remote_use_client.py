"""Allowlisted remote Use projections over the shared native HTTP transport."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from potbot.desktop_settings_client import (
    NativeSettingsClient,
    NativeSettingsError,
    _choice,
    _date,
    _hash,
    _text,
    _uuid,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.remote_connections import progress
from potbot.domain.remote_use import inventory, run_review


class RemoteUseClient:
    def __init__(self, client: NativeSettingsClient) -> None:
        self.client = client

    def _scope(self, value: Any, principal: str) -> WorkspaceContext:
        context = WorkspaceContext(UUID(self.client.connection.workspace_id), UUID(principal))
        if value["workspaceId"] != str(context.workspace_id) or value["principalId"] != principal:
            raise NativeSettingsError("scope")
        return context

    def read(self, principal: str, connection: dict[str, Any]) -> dict[str, Any]:
        try:
            self.client.read("catalogue", principal)
            raw = self.client._call(
                "remote_use", request_id=connection["requestId"], subresource="use"
            )
            context = self._scope(raw, principal)
            if (
                set(raw)
                != {"schema", "workspaceId", "principalId", "connection", "inventory", "checks"}
                or raw["schema"] != "potbot.remote-use/1"
            ):
                raise ValueError
            current = progress(raw["connection"], connection["review"], context)
            if current["state"] != "connected" or current["nodeId"] != connection["nodeId"]:
                raise ValueError
            observed = inventory(raw["inventory"], context, current) if raw["inventory"] else None
            if (
                type(raw["checks"]) is not list
                or len(raw["checks"]) > 50
                or observed is None
                and raw["checks"]
            ):
                raise ValueError
            choices = []
            for row in raw["checks"]:
                if set(row) != {
                    "selectionId",
                    "checkJobId",
                    "bindingSha256",
                    "profileSha256",
                    "operationId",
                    "name",
                    "episodeId",
                    "expiresAt",
                }:
                    raise ValueError
                selected = {
                    name: _uuid(row[name]) for name in ("selectionId", "checkJobId", "episodeId")
                }
                selected.update(
                    {
                        name: _hash(row[name])
                        for name in ("bindingSha256", "profileSha256", "operationId")
                    }
                )
                selected.update(name=_text(row["name"]), expiresAt=_date(row["expiresAt"]))
                if observed is None or not any(
                    item["operationId"] == selected["operationId"]
                    and item["profileSha256"] == selected["profileSha256"]
                    for item in observed["items"]
                ):
                    raise ValueError
                choices.append(selected)
            if len({row["checkJobId"] for row in choices}) != len(choices):
                raise ValueError
            return {**raw, "connection": current, "inventory": observed, "checks": choices}
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None

    def run(self, principal: str, value: Any, *, status: bool = False) -> dict[str, Any]:
        try:
            selected = run_review(value)
            self.client.read("catalogue", principal)
            raw = self.client._call(
                "remote_use",
                "POST",
                selected,
                request_id=selected["connectionRequestId"],
                subresource="run-status" if status else "runs",
            )
            self._scope(raw, principal)
            if (
                set(raw) != {"schema", "workspaceId", "principalId", "review", "job"}
                or raw["schema"] != "potbot.remote-use-run/1"
                or raw["review"] != selected
            ):
                raise ValueError
            job = raw["job"]
            if set(job) != {"id", "state", "episode_id", "dispatched_at", "result", "error_code"}:
                raise ValueError
            projected = {
                "id": _uuid(job["id"]),
                "episode_id": _uuid(job["episode_id"]),
                "state": _choice(
                    job["state"],
                    {
                        "queued",
                        "running",
                        "cancelling",
                        "succeeded",
                        "failed",
                        "cancelled",
                        "indeterminate",
                    },
                ),
                "dispatched_at": _date(job["dispatched_at"]) if job["dispatched_at"] else None,
                "error_code": _text(job["error_code"], 100) if job["error_code"] else None,
            }
            return {**raw, "job": projected}
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None

    def result(self, principal: str, value: Any) -> dict[str, Any]:
        try:
            selected = run_review(value)
            self.client.read("catalogue", principal)
            raw = self.client._call(
                "remote_use",
                "POST",
                selected,
                request_id=selected["connectionRequestId"],
                subresource="run-result",
            )
            self._scope(raw, principal)
            if (
                set(raw)
                != {
                    "schema",
                    "workspaceId",
                    "principalId",
                    "review",
                    "jobId",
                    "text",
                    "truncated",
                    "artifactId",
                }
                or raw["schema"] != "potbot.remote-use-result/1"
                or raw["review"] != selected
                or not isinstance(raw["text"], str)
                or len(raw["text"]) > 65536
                or type(raw["truncated"]) is not bool
            ):
                raise ValueError
            _uuid(raw["jobId"])
            if raw["artifactId"] is not None:
                _uuid(raw["artifactId"])
            return dict(raw)
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None
