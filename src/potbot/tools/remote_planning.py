"""The CLI and native UI share one public, non-mutating planning contract."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.remote_workspaces import RemoteNode
from potbot.tools.remote_preflight import HostObservation, ReleasePin, provisioning_manifest


def public_uuid(value: Any) -> UUID:
    if not isinstance(value, str):
        raise InvalidInputError("A canonical public UUID is required.")
    identity = UUID(value)
    if str(identity) != value or not identity.int:
        raise InvalidInputError("A canonical public UUID is required.")
    return identity


def plan_from_value(value: Any) -> dict[str, Any]:
    """Validate public selections and call the existing deterministic planner."""
    try:
        required = {"node", "observation", "releases", "target_workspace_id", "project_root"}
        if (
            not isinstance(value, dict)
            or not required <= value.keys()
            or value.keys() - required - {"minimum_disk_bytes"}
            or len(json.dumps(value, allow_nan=False).encode("utf-8")) > 65_536
            or not isinstance(value["node"], dict)
            or not isinstance(value["observation"], dict)
            or not isinstance(value["releases"], list)
            or len(value["releases"]) != 2
        ):
            raise ValueError
        registration = dict(value["node"])
        for key in ("id", "workspace_id", "owner_principal_id"):
            registration[key] = public_uuid(registration[key])
        node = RemoteNode(**registration)
        return provisioning_manifest(
            node,
            HostObservation(**value["observation"]),
            tuple(ReleasePin(**item) for item in value["releases"]),
            target_workspace_id=public_uuid(value["target_workspace_id"]),
            project_root=value["project_root"],
            minimum_disk_bytes=value.get("minimum_disk_bytes", 1_073_741_824),
        )
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OverflowError):
        raise InvalidInputError("The public provisioning selections are invalid.") from None


def scoped_preview(context: WorkspaceContext, value: Any) -> dict[str, Any]:
    plan = plan_from_value(value)
    node = plan["manifest"]["node"]
    if (
        node["workspace_id"] != str(context.workspace_id)
        or node["owner_principal_id"] != str(context.principal_id)
        or plan["manifest"]["target_workspace_id"] == str(context.workspace_id)
    ):
        raise ScopeDeniedError("The planning draft belongs to another workspace or principal.")
    return {
        "schema": "potbot-remote-planning/v1",
        "workspaceId": str(context.workspace_id),
        "principalId": str(context.principal_id),
        "plan": plan,
    }
