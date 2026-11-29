"""Exact public planning receipts and private, explicitly saved review recovery."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

from potbot.desktop_settings_client import NativeSettingsError, _json
from potbot.desktop_settings_state import RevocationJournal
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError
from potbot.domain.serialization import content_hash
from potbot.tools.remote_planning import public_uuid, scoped_preview
from potbot.tools.remote_preflight import HostObservation

MAX_SAVED = 131_072


def expected_preview(value: Any, workspace: str, principal: str) -> dict[str, Any]:
    try:
        return scoped_preview(
            WorkspaceContext(public_uuid(workspace), public_uuid(principal)), value
        )
    except (DomainError, ValueError, TypeError):
        raise NativeSettingsError("configuration") from None


def project_preview(raw: Any, value: Any, workspace: str, principal: str) -> dict[str, Any]:
    expected = expected_preview(value, workspace, principal)
    if raw != expected or content_hash(raw) != content_hash(expected):
        raise NativeSettingsError("invalid_response")
    # Return our validated public projection, never extra server diagnostics.
    return expected


def imported_observation(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            raw = stream.read(65_537)
        if len(raw) > 65_536:
            raise ValueError
        value = _json(raw)
        if isinstance(value, dict) and set(value) == {"result"}:
            value = value["result"]
        if isinstance(value, dict) and value.get("schema") == "workspace.host-observation/1":
            if (
                set(value)
                != {
                    "schema",
                    "source",
                    "observed_at",
                    "pid",
                    "observation",
                    "remote_route_qualified",
                }
                or value["remote_route_qualified"] is not False
            ):
                raise ValueError
            value = value["observation"]
        HostObservation(**value)
        return dict(value)
    except (OSError, ValueError, TypeError, DomainError, RecursionError, UnicodeError):
        raise NativeSettingsError("configuration") from None


def saved_review(raw: Any) -> dict[str, Any]:
    try:
        if not isinstance(raw, dict) or set(raw) != {"requestId", "input", "manifestSha256"}:
            raise ValueError
        value = raw["input"]
        workspace = value["node"]["workspace_id"]
        principal = value["node"]["owner_principal_id"]
        preview = expected_preview(value, workspace, principal)
        if (
            raw["requestId"] != value["node"]["id"]
            or raw["manifestSha256"] != preview["plan"]["manifest_sha256"]
        ):
            raise ValueError
        return {
            "requestId": raw["requestId"],
            "input": value,
            "manifestSha256": raw["manifestSha256"],
        }
    except (ValueError, TypeError, KeyError, NativeSettingsError):
        raise NativeSettingsError("journal") from None


class PlanningJournal:
    """Immutable public review snapshots; loading never invokes a backend."""

    def __init__(self, directory: Path) -> None:
        self.storage = RevocationJournal(directory)

    maximum = MAX_SAVED

    @staticmethod
    def validate(value: Any) -> dict[str, Any]:
        return saved_review(value)

    @staticmethod
    def scope(value: dict[str, Any], workspace: str, principal: str) -> bool:
        return (workspace, principal) == (
            value["input"]["node"]["workspace_id"],
            value["input"]["node"]["owner_principal_id"],
        )

    def save(self, workspace: str, principal: str, value: dict[str, Any]) -> dict[str, Any]:
        preview = expected_preview(value, workspace, principal)
        return self.storage.store(
            workspace,
            principal,
            {
                "requestId": value["node"]["id"],
                "input": value,
                "manifestSha256": preview["plan"]["manifest_sha256"],
            },
            validator=saved_review,
            maximum=MAX_SAVED,
            specific=True,
        )

    def load(self, workspace: str, principal: str) -> list[dict[str, Any]]:
        try:
            public_uuid(workspace)
            public_uuid(principal)
            directory = self.storage.directory
            for path in (directory.parent.parent, directory.parent, directory):
                if not path.exists() and not path.is_symlink():
                    return []
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise ValueError
            rows = []
            with os.scandir(directory) as entries:
                for index, entry in enumerate(entries):
                    if index >= 100 or not re.fullmatch(r"[0-9a-f]{64}\.json", entry.name):
                        raise ValueError
                    path = Path(entry.path)
                    info = path.lstat()
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & 0x400
                    ):
                        raise ValueError
                    descriptor = os.open(
                        path,
                        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0),
                    )
                    with os.fdopen(descriptor, "rb") as stream:
                        opened = os.fstat(stream.fileno())
                        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                            raise ValueError
                        raw = stream.read(self.maximum + 1)
                    if len(raw) > self.maximum:
                        raise ValueError
                    record = _json(raw)
                    if set(record) != {"workspaceId", "principalId", "review"}:
                        raise ValueError
                    public_uuid(record["workspaceId"])
                    public_uuid(record["principalId"])
                    body = self.validate(record["review"])
                    if not self.scope(body, record["workspaceId"], record["principalId"]):
                        raise ValueError
                    key = content_hash(
                        {
                            "workspace": record["workspaceId"],
                            "principal": record["principalId"],
                            **body,
                        }
                    )
                    if entry.name != key + ".json":
                        raise ValueError
                    if (record["workspaceId"], record["principalId"]) == (workspace, principal):
                        rows.append((info.st_mtime_ns, entry.name, body))
            return [body for _time, _name, body in sorted(rows, reverse=True)]
        except Exception:
            raise NativeSettingsError("journal") from None


class ProvisioningJournal(PlanningJournal):
    """Save the exact confirmed request before POST; restart only loads it."""

    maximum = 262_144

    @staticmethod
    def validate(value: Any) -> dict[str, Any]:
        from potbot.domain.remote_provisioning import review

        return review(value)

    @staticmethod
    def scope(value: dict[str, Any], workspace: str, principal: str) -> bool:
        from potbot.domain.remote_provisioning import review

        review(value, WorkspaceContext(public_uuid(workspace), public_uuid(principal)))
        return True

    def save(self, workspace: str, principal: str, value: dict[str, Any]) -> dict[str, Any]:
        try:
            self.scope(value, workspace, principal)
            return self.storage.store(
                workspace,
                principal,
                value,
                validator=self.validate,
                maximum=self.maximum,
                specific=True,
            )
        except Exception:
            raise NativeSettingsError("journal") from None
