"""Target-local durable effect spool, never a replacement for Home's task database."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.errors import BudgetUnavailableError, RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_execution import effect_sha256, envelope
from potbot.domain.serialization import canonical_json


class EffectJournal:
    def __init__(self, directory: Path, *, expected_uid: int = 0) -> None:
        # The production constructor always uses uid 0. Explicit isolated test
        # ownership can exercise journal recovery without claiming root custody.
        if not directory.is_absolute() or directory.resolve() != directory:
            raise ScopeDeniedError("The native effect spool must be canonical and private")
        directory.mkdir(mode=0o700, parents=False, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid or info.st_mode & 0o077:
            raise ScopeDeniedError("The native effect spool belongs to another account")
        self.directory = directory
        self.path = directory / "effects.sqlite3"
        if self.path.exists() or self.path.is_symlink():
            found = self.path.lstat()
            if (
                not stat.S_ISREG(found.st_mode)
                or found.st_uid != expected_uid
                or found.st_mode & 0o077
                or found.st_nlink != 1
            ):
                raise ScopeDeniedError("The native effect spool database is redirected or exposed")
        else:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        with self.transaction() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS effects (
                effect_id TEXT PRIMARY KEY, effect_sha256 TEXT NOT NULL, envelope TEXT NOT NULL,
                state TEXT NOT NULL, unit TEXT NOT NULL UNIQUE, boot_id TEXT NOT NULL,
                lease_expires TEXT NOT NULL, sequence INTEGER NOT NULL DEFAULT 1,
                outcome TEXT, acknowledged INTEGER NOT NULL DEFAULT 0)""")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS allocations(effect_id TEXT PRIMARY KEY, memory_bytes INTEGER NOT NULL, boot_id TEXT NOT NULL)"
            )

    @contextmanager
    def transaction(self) -> Any:
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()

    def intent(
        self,
        value: Any,
        *,
        boot_id: str,
        memory_bytes: int | None = None,
        capacity_bytes: int | None = None,
        max_active: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        selected = envelope(value)
        fingerprint = effect_sha256(selected)
        with self.transaction() as connection:
            found = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (selected["effectId"],)
            ).fetchone()
            if found:
                if found["effect_sha256"] != fingerprint:
                    raise RevisionConflictError(
                        "The remote effect identifier already names different work"
                    )
                return self.project(found), False
            if memory_bytes is not None:
                if (
                    type(memory_bytes) is not int
                    or memory_bytes <= 0
                    or type(capacity_bytes) is not int
                    or capacity_bytes < memory_bytes
                    or type(max_active) is not int
                    or not 1 <= max_active <= 32
                ):
                    raise BudgetUnavailableError(
                        "The native operation exceeds its node resource allowance"
                    )
                connection.execute("DELETE FROM allocations WHERE boot_id<>?", (boot_id,))
                usage = connection.execute(
                    "SELECT count(*) AS count,COALESCE(sum(memory_bytes),0) AS bytes FROM allocations"
                ).fetchone()
                if usage["count"] >= max_active or usage["bytes"] + memory_bytes > capacity_bytes:
                    raise BudgetUnavailableError(
                        "The native node has no free execution reservation"
                    )
                connection.execute(
                    "INSERT INTO allocations VALUES(?,?,?)",
                    (selected["effectId"], memory_bytes, boot_id),
                )
            unit = "potbot-rw-" + UUID(selected["effectId"]).hex + ".service"
            connection.execute(
                "INSERT INTO effects(effect_id,effect_sha256,envelope,state,unit,boot_id,lease_expires) "
                "VALUES(?,?,?,'intent',?,?,?)",
                (
                    selected["effectId"],
                    fingerprint,
                    canonical_json(selected),
                    unit,
                    boot_id,
                    selected["expiresAt"],
                ),
            )
            found = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (selected["effectId"],)
            ).fetchone()
            return self.project(found), True

    def release_resources(self, effect_id: str) -> None:
        """Root executor calls this only after proving the owned processes gone."""
        with self.transaction() as connection:
            connection.execute("DELETE FROM allocations WHERE effect_id=?", (effect_id,))

    @staticmethod
    def project(row: Any) -> dict[str, Any]:
        return {
            "effectId": row["effect_id"],
            "effectSha256": row["effect_sha256"],
            "state": row["state"],
            "unit": row["unit"],
            "bootId": row["boot_id"],
            "leaseExpiresAt": row["lease_expires"],
            "sequence": row["sequence"],
            "outcome": json.loads(row["outcome"]) if row["outcome"] else None,
        }

    def read(self, effect_id: str) -> dict[str, Any]:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (effect_id,)
            ).fetchone()
            if row is None:
                raise ScopeDeniedError(
                    "The effect is absent; absence is not authority to relaunch it"
                )
            return self.project(row)

    def binding(self, effect_id: str) -> dict[str, Any]:
        """Controller-only original binding, never a public journal projection."""
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT envelope FROM effects WHERE effect_id=?", (effect_id,)
            ).fetchone()
            if row is None:
                raise ScopeDeniedError("Remote effect binding is absent")
            return envelope(json.loads(row["envelope"]))

    def transition(
        self,
        effect_id: str,
        *,
        expected_sequence: int,
        state: str,
        outcome: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if state not in {"running", "succeeded", "failed", "cancelled", "outcome_unknown"}:
            raise ValueError("Unknown remote effect state")
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (effect_id,)
            ).fetchone()
            if row is None or row["sequence"] != expected_sequence:
                raise RevisionConflictError("Remote effect changed during reconciliation")
            if row["state"] in {"succeeded", "failed", "cancelled"}:
                raise RevisionConflictError(
                    "A terminal remote effect cannot change or execute again"
                )
            encoded = canonical_json(outcome) if outcome is not None else None
            if encoded is not None and len(encoded.encode()) > 4096:
                raise ValueError("Outcome metadata requires artifact references")
            connection.execute(
                "UPDATE effects SET state=?,outcome=?,sequence=sequence+1 WHERE effect_id=?",
                (state, encoded, effect_id),
            )
            row = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (effect_id,)
            ).fetchone()
            return self.project(row)

    def renew(self, value: Any, *, boot_id: str, now: datetime | None = None) -> dict[str, Any]:
        selected = envelope(value)
        current = now or datetime.now(UTC)
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (selected["effectId"],)
            ).fetchone()
            if (
                row is None
                or row["effect_sha256"] != effect_sha256(selected)
                or row["boot_id"] != boot_id
                or row["state"] not in {"intent", "running"}
                or datetime.fromisoformat(row["lease_expires"]) <= current
                or not current < datetime.fromisoformat(selected["expiresAt"])
            ):
                raise ScopeDeniedError("An expired, changed or restarted effect cannot be renewed")
            # No revival or shortening, and no new execution on a fresh lease.
            if datetime.fromisoformat(selected["expiresAt"]) > datetime.fromisoformat(
                row["lease_expires"]
            ):
                connection.execute(
                    "UPDATE effects SET lease_expires=?,sequence=sequence+1 WHERE effect_id=?",
                    (selected["expiresAt"], selected["effectId"]),
                )
            row = connection.execute(
                "SELECT * FROM effects WHERE effect_id=?", (selected["effectId"],)
            ).fetchone()
            return self.project(row)

    def active(self) -> list[dict[str, Any]]:
        with self.transaction() as connection:
            return [
                self.project(row)
                for row in connection.execute(
                    "SELECT * FROM effects WHERE state IN ('intent','running','outcome_unknown') ORDER BY effect_id LIMIT 101"
                )
            ]
