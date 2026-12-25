"""Pure exact-record read preflight, not dispatch or authorization."""

from __future__ import annotations

import re
from typing import Any

_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,80}\Z", re.ASCII)
_TOOL_CONTRACT = {"record_id": "string", "revision": "integer", "fields": "array[string]"}
_RECORD_FIELDS = {
    "record_id",
    "alias",
    "workspace",
    "revision",
    "current",
    "read_allowed",
    "allowed_fields",
}


def _token(value: object) -> bool:
    return type(value) is str and _TOKEN.fullmatch(value) is not None


def _field_list(value: object) -> bool:
    return (
        type(value) is list
        and 1 <= len(value) <= 64
        and all(_token(field) for field in value)
        and len(set(value)) == len(value)
    )


def resolve_exact_read(
    *,
    workspace: str,
    alias: str,
    revision: int | None,
    fields: list[str],
    records: list[dict[str, Any]],
    tool: dict[str, Any],
) -> dict[str, Any] | None:
    """Resolve only a trusted, explicit binding supplied by the controller.

    No natural-language guessing, permission minting, external action or
    fallback to latest revision. The caller must independently validate
    provenance and current gateway authorization before any dispatch.
    """
    if (
        not _token(workspace)
        or not _token(alias)
        or type(revision) is not int
        or not 0 <= revision <= 2**31 - 1
        or not _field_list(fields)
        or type(tool) is not dict
        or set(tool) != {"name", "approved", "available", "arguments"}
        or tool["name"] != "read_record"
        or tool["approved"] is not True
        or tool["available"] is not True
        or tool["arguments"] != _TOOL_CONTRACT
        or type(records) is not list
        or not 1 <= len(records) <= 256
    ):
        return None
    seen: set[str] = set()
    matching: list[dict[str, Any]] = []
    for row in records:
        if (
            type(row) is not dict
            or not _RECORD_FIELDS <= set(row)
            or not all(_token(row[key]) for key in ("record_id", "alias", "workspace"))
            or type(row["revision"]) is not int
            or not 0 <= row["revision"] <= 2**31 - 1
            or type(row["current"]) is not bool
            or type(row["read_allowed"]) is not bool
            or type(row["allowed_fields"]) is not list
            or len(row["allowed_fields"]) > 64
            or any(not _token(field) for field in row["allowed_fields"])
            or len(set(row["allowed_fields"])) != len(row["allowed_fields"])
            or row["record_id"] in seen
        ):
            return None
        seen.add(row["record_id"])
        if (
            row["workspace"] == workspace
            and row["alias"] == alias
            and row["revision"] == revision
            and row["current"]
        ):
            matching.append(row)
    if len(matching) != 1:
        return None
    record = matching[0]
    if not record["read_allowed"] or not set(fields) <= set(record["allowed_fields"]):
        return None
    return {
        "tool": "read_record",
        "arguments": {
            "record_id": record["record_id"],
            "revision": revision,
            "fields": sorted(fields),
        },
    }


def fence_exact_read_proposal(
    proposal: object,
    *,
    workspace: str,
    alias: str,
    revision: int | None,
    fields: list[str],
    records: list[dict[str, Any]],
    tool: dict[str, Any],
) -> dict[str, Any] | None:
    """Reject inconsistent or invalid proposals; never create/repair an action."""
    trusted = resolve_exact_read(
        workspace=workspace,
        alias=alias,
        revision=revision,
        fields=fields,
        records=records,
        tool=tool,
    )
    if (
        trusted is None
        or type(proposal) is not dict
        or set(proposal) != {"tool", "arguments"}
        or proposal["tool"] != "read_record"
        or type(proposal["arguments"]) is not dict
    ):
        return None
    args = proposal["arguments"]
    if (
        set(args) != {"record_id", "revision", "fields"}
        or not _token(args["record_id"])
        or type(args["revision"]) is not int
        or not _field_list(args["fields"])
        or proposal != trusted
    ):
        return None
    return trusted
