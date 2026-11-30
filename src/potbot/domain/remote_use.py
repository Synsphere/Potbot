"""Bounded native inventory and selected-task run reviews for one remote node."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.live_controls import digest, identity


def run_review(value: Any) -> dict[str, Any]:
    try:
        fields = {
            "requestId",
            "connectionRequestId",
            "connectionId",
            "nodeId",
            "selectionId",
            "checkJobId",
            "bindingSha256",
            "profileSha256",
            "operationId",
            "confirm",
        }
        if type(value) is not dict or set(value) != fields or value["confirm"] is not True:
            raise ValueError
        for name in (
            "requestId",
            "connectionRequestId",
            "connectionId",
            "nodeId",
            "selectionId",
            "checkJobId",
        ):
            identity(value[name])
        for name in ("bindingSha256", "profileSha256", "operationId"):
            digest(value[name])
        return dict(value)
    except (ValueError, TypeError, KeyError):
        raise InvalidInputError(
            "Remote use requires the exact retained task check and selected node"
        ) from None


def inventory(value: Any, context: WorkspaceContext, connection: dict[str, Any]) -> dict[str, Any]:
    try:
        keys = {
            "schema",
            "workspaceId",
            "principalId",
            "connectionId",
            "nodeId",
            "targetWorkspaceId",
            "environmentSha256",
            "observedAt",
            "expiresAt",
            "items",
        }
        current = connection["receipt"]
        if (
            type(value) is not dict
            or set(value) != keys
            or value["schema"] != "potbot.remote-use-inventory/1"
            or value["workspaceId"] != str(context.workspace_id)
            or value["principalId"] != str(context.principal_id)
            or current is None
            or any(
                value[name] != current[name]
                for name in ("connectionId", "nodeId", "targetWorkspaceId", "environmentSha256")
            )
            or type(value["items"]) is not list
            or len(value["items"]) > 32
        ):
            raise ValueError
        at, expires = (datetime.fromisoformat(value[name]) for name in ("observedAt", "expiresAt"))
        if (
            at.utcoffset() is None
            or expires.utcoffset() is None
            or not 0 < (expires - at).total_seconds() <= 30
        ):
            raise ValueError
        seen = set()
        for item in value["items"]:
            fields = {
                "operationId",
                "operationRef",
                "profileSha256",
                "name",
                "kind",
                "version",
                "installationSha256",
                "environmentSha256",
                "inputType",
                "outputType",
                "qualification",
            }
            if type(item) is not dict or set(item) != fields:
                raise ValueError
            for name in ("operationId", "profileSha256", "installationSha256", "environmentSha256"):
                digest(item[name])
            for name in ("name", "version", "operationRef", "inputType", "outputType"):
                if (
                    not isinstance(item[name], str)
                    or not 1 <= len(item[name]) <= 240
                    or any(ord(char) < 32 or ord(char) == 127 for char in item[name])
                ):
                    raise ValueError
            if (
                item["kind"] not in {"tool", "model", "application"}
                or item["qualification"] not in {"installed", "qualified", "unavailable"}
                or item["environmentSha256"] != value["environmentSha256"]
                or item["operationId"] in seen
            ):
                raise ValueError
            seen.add(item["operationId"])
        return dict(value)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ScopeDeniedError(
            "The native inventory is invalid or belongs to another connection"
        ) from None
