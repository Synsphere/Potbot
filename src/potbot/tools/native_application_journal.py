"""Durable native application intents sharing the node's existing capacity ledger."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_applications import STATES, launch, launch_sha256
from potbot.domain.serialization import canonical_json
from potbot.tools.native_capacity import reserve
from potbot.tools.remote_effect_journal import EffectJournal


class ApplicationJournal:
    def __init__(self, effects: EffectJournal) -> None:
        self.effects = effects
        with effects.transaction() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS applications(
                session_id TEXT PRIMARY KEY, launch_sha256 TEXT NOT NULL, launch TEXT NOT NULL,
                state TEXT NOT NULL, unit TEXT NOT NULL UNIQUE, boot_id TEXT NOT NULL,
                sequence INTEGER NOT NULL, pid INTEGER, reason TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")

    @staticmethod
    def allocation(session_id: str) -> str:
        return "app:" + str(UUID(session_id))

    @staticmethod
    def project(row: Any) -> dict[str, Any]:
        selected = launch(json.loads(row["launch"]))
        return {
            "sessionId": row["session_id"],
            "state": row["state"],
            "sequence": row["sequence"],
            "operationId": selected["operationId"],
            "installationSha256": selected["installationSha256"],
            "environmentSha256": selected["environmentSha256"],
            "guiEpoch": selected["guiEpoch"],
            "pid": row["pid"],
            "reason": row["reason"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def intent(
        self, value: Any, *, boot_id: str, memory_bytes: int, capacity_bytes: int, max_active: int
    ) -> tuple[dict[str, Any], bool]:
        selected = launch(value)
        fingerprint = launch_sha256(selected)
        with self.effects.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM applications WHERE session_id=?", (selected["sessionId"],)
            ).fetchone()
            if row:
                if row["launch_sha256"] != fingerprint:
                    raise RevisionConflictError(
                        "The native application identifier already names another launch"
                    )
                return self.project(row), False
            reserve(
                connection,
                self.allocation(selected["sessionId"]),
                boot_id=boot_id,
                memory_bytes=memory_bytes,
                capacity_bytes=capacity_bytes,
                max_active=max_active,
            )
            now = datetime.now(UTC).isoformat()
            connection.execute(
                "INSERT INTO applications VALUES(?,?,?,'intent',?,?,1,NULL,'launch_intent_retained',?,?)",
                (
                    selected["sessionId"],
                    fingerprint,
                    canonical_json(selected),
                    "potbot-ra-" + UUID(selected["sessionId"]).hex + ".service",
                    boot_id,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM applications WHERE session_id=?", (selected["sessionId"],)
            ).fetchone()
            return self.project(row), True

    def record(self, session_id: str) -> dict[str, Any]:
        with self.effects.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM applications WHERE session_id=?", (str(UUID(session_id)),)
            ).fetchone()
            if row is None:
                raise ScopeDeniedError("The original native application session is absent")
            return dict(row)

    def transition(
        self,
        session_id: str,
        *,
        expected_sequence: int,
        state: str,
        reason: str,
        pid: int | None = None,
    ) -> dict[str, Any]:
        if (
            state not in STATES - {"intent"}
            or not isinstance(reason, str)
            or re.fullmatch(r"[a-z0-9_]{1,100}", reason) is None
            or type(expected_sequence) is not int
            or expected_sequence < 1
            or (pid is not None and (type(pid) is not int or pid < 1))
        ):
            raise ValueError("Invalid native application state")
        with self.effects.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM applications WHERE session_id=?", (session_id,)
            ).fetchone()
            if row is None or row["sequence"] != expected_sequence or row["state"] == "closed":
                raise RevisionConflictError("The native application state changed or is terminal")
            connection.execute(
                "UPDATE applications SET state=?,reason=?,pid=?,updated_at=?,sequence=sequence+1 WHERE session_id=?",
                (state, reason, pid, datetime.now(UTC).isoformat(), session_id),
            )
            row = connection.execute(
                "SELECT * FROM applications WHERE session_id=?", (session_id,)
            ).fetchone()
            return self.project(row)

    def active(self) -> list[dict[str, Any]]:
        with self.effects.transaction() as connection:
            return [
                self.project(row)
                for row in connection.execute(
                    "SELECT * FROM applications WHERE state<>'closed' ORDER BY created_at DESC LIMIT 33"
                )
            ]
