"""Exact remote effect/lease envelope; values alone confer no authority."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.live_controls import digest, identity
from potbot.domain.remote_workspaces import WorkspaceControlGrant
from potbot.domain.serialization import canonical_json, content_hash

FIELDS = {
    "schema",
    "effectId",
    "jobId",
    "agentId",
    "leaseId",
    "sourceWorkspaceId",
    "targetWorkspaceId",
    "sourceNodeId",
    "targetNodeId",
    "principalId",
    "grantId",
    "grantRevision",
    "revocationGeneration",
    "grantSha256",
    "taskRevisionId",
    "taskSha256",
    "installationSha256",
    "environmentSha256",
    "operationId",
    "permission",
    "input",
    "inputSha256",
    "issuedAt",
    "expiresAt",
}
PERMISSIONS = frozenset({"tool.execute", "model.invoke", "apps.launch"})


def envelope(value: Any) -> dict[str, Any]:
    try:
        if (
            type(value) is not dict
            or set(value) != FIELDS
            or value["schema"] != "potbot.remote-effect/1"
        ):
            raise ValueError
        for name in (
            "effectId",
            "jobId",
            "agentId",
            "leaseId",
            "sourceWorkspaceId",
            "targetWorkspaceId",
            "sourceNodeId",
            "targetNodeId",
            "principalId",
            "grantId",
            "taskRevisionId",
        ):
            identity(value[name])
        for name in (
            "grantSha256",
            "taskSha256",
            "installationSha256",
            "environmentSha256",
            "operationId",
            "inputSha256",
        ):
            digest(value[name])
        for name in ("grantRevision", "revocationGeneration"):
            if type(value[name]) is not int or not 1 <= value[name] < 2**53:
                raise ValueError
        if (
            value["permission"] not in PERMISSIONS
            or value["sourceWorkspaceId"] == value["targetWorkspaceId"]
            or value["sourceNodeId"] == value["targetNodeId"]
            or type(value["input"]) is not dict
            or content_hash(value["input"]) != value["inputSha256"]
        ):
            raise ValueError
        start, end = (datetime.fromisoformat(value[name]) for name in ("issuedAt", "expiresAt"))
        if (
            start.utcoffset() is None
            or end.utcoffset() is None
            or not 0 < (end - start).total_seconds() <= 30
        ):
            raise ValueError
        raw = canonical_json(value)
        if len(raw.encode()) > 5000:
            raise ValueError
        return dict(json.loads(raw))
    except (ValueError, TypeError, KeyError, OverflowError):
        raise InvalidInputError(
            "Remote work requires its bounded immutable effect and fresh lease"
        ) from None


def effect_sha256(value: Any) -> str:
    """Lease renewal never changes the identity or contents of the original effect."""
    selected = envelope(value)
    return content_hash(
        {
            name: item
            for name, item in selected.items()
            if name not in {"leaseId", "issuedAt", "expiresAt"}
        }
    )


@dataclass(frozen=True)
class TargetAuthority:
    workspace_id: UUID
    node_id: UUID
    source_workspace_id: UUID
    source_node_id: UUID
    source_syn_sha256: str

    def authorize(
        self,
        value: Any,
        authenticated_sender: str,
        grant: WorkspaceControlGrant,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        selected = envelope(value)
        current = now or datetime.now(UTC)
        if (
            authenticated_sender != self.source_syn_sha256
            or selected["sourceWorkspaceId"] != str(self.source_workspace_id)
            or selected["sourceNodeId"] != str(self.source_node_id)
            or selected["targetWorkspaceId"] != str(self.workspace_id)
            or selected["targetNodeId"] != str(self.node_id)
            or selected["grantId"] != str(grant.id)
            or selected["grantSha256"] != content_hash(grant.to_dict())
            or not datetime.fromisoformat(selected["issuedAt"])
            <= current
            < datetime.fromisoformat(selected["expiresAt"])
        ):
            raise ScopeDeniedError(
                "Remote effect differs from the authenticated direct source and current lease"
            )
        grant.authorize(
            WorkspaceContext(self.source_workspace_id, UUID(selected["principalId"])),
            target_workspace_id=self.workspace_id,
            permission=selected["permission"],
            expected_revision=selected["grantRevision"],
            revocation_generation=selected["revocationGeneration"],
            now=current,
        )
        return selected
