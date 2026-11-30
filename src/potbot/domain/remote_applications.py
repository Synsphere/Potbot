"""Fixed native application launch identities and public session projections."""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.live_controls import digest, identity
from potbot.domain.serialization import content_hash

LAUNCH = "potbot.remote-application-launch/1"
STATES = frozenset({"intent", "running", "stopping", "closed", "outcome_unknown"})


def launch(value: Any) -> dict[str, Any]:
    try:
        if (
            type(value) is not dict
            or set(value)
            != {
                "schema",
                "sessionId",
                "operationId",
                "installationSha256",
                "environmentSha256",
                "guiEpoch",
                "lease",
            }
            or value["schema"] != LAUNCH
            or type(value["lease"]) is not dict
        ):
            raise ValueError
        for key in ("sessionId", "guiEpoch"):
            identity(value[key])
        for key in ("operationId", "installationSha256", "environmentSha256"):
            digest(value[key])
        # Full native source/grant/freshness validation occurs in control_lease.
        # Preserve exactly this launch and its original actor in durable storage.
        return dict(value)
    except (ValueError, KeyError, TypeError):
        raise InvalidInputError(
            "Native application launch differs from the installed recipe"
        ) from None


def launch_sha256(value: Any) -> str:
    selected = launch(value)
    lease = selected.pop("lease")
    return content_hash(
        {
            **selected,
            "authority": {
                key: lease[key]
                for key in (
                    "sourceWorkspaceId",
                    "sourceNodeId",
                    "targetWorkspaceId",
                    "targetNodeId",
                    "principalId",
                    "grantId",
                    "grantRevision",
                    "revocationGeneration",
                    "grantSha256",
                    "permission",
                )
            },
        }
    )


def review(value: Any) -> dict[str, Any]:
    """Exact human launch/stop review, separate from Agent task identity."""
    try:
        common = {"requestId", "connectionRequestId", "connectionId", "nodeId", "action", "confirm"}
        extra = (
            {"profileSha256", "operationId", "installationSha256", "environmentSha256", "guiEpoch"}
            if value["action"] == "launch"
            else {"sessionId"}
        )
        if (
            type(value) is not dict
            or set(value) != common | extra
            or value["action"] not in {"launch", "stop"}
            or value["confirm"] is not True
        ):
            raise ValueError
        for name in ("requestId", "connectionRequestId", "connectionId", "nodeId"):
            identity(value[name])
        if value["action"] == "launch":
            identity(value["guiEpoch"])
            for name in ("profileSha256", "operationId", "installationSha256", "environmentSha256"):
                digest(value[name])
        else:
            identity(value["sessionId"])
        return dict(value)
    except (ValueError, TypeError, KeyError):
        raise InvalidInputError(
            "An exact confirmed native application review is required"
        ) from None


def session(value: Any) -> dict[str, Any]:
    import re
    from datetime import datetime

    try:
        if (
            type(value) is not dict
            or set(value)
            != {
                "sessionId",
                "state",
                "sequence",
                "operationId",
                "installationSha256",
                "environmentSha256",
                "guiEpoch",
                "pid",
                "reason",
                "createdAt",
                "updatedAt",
            }
            or value["state"] not in STATES
            or type(value["sequence"]) is not int
            or value["sequence"] < 1
            or (value["pid"] is not None and (type(value["pid"]) is not int or value["pid"] < 1))
            or not isinstance(value["reason"], str)
            or re.fullmatch(r"[a-z0-9_]{1,100}", value["reason"]) is None
        ):
            raise ValueError
        for name in ("sessionId", "guiEpoch"):
            identity(value[name])
        for name in ("operationId", "installationSha256", "environmentSha256"):
            digest(value[name])
        for name in ("createdAt", "updatedAt"):
            if datetime.fromisoformat(value[name]).utcoffset() is None:
                raise ValueError
        return dict(value)
    except (ValueError, TypeError, KeyError):
        raise InvalidInputError("Native application session projection is invalid") from None
