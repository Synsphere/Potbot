"""Operator-reviewed, one-shot, session-scoped public HTTPS approvals.

An unavailable navigation may request review but never changes network policy.
Only a protected operator decision or its exact remembered host rule can
create a new read-only browser. The previous navigation is definitely
undispatched and is not replayed. Pending requests expire; explicitly
remembered rules persist without credentials or URL paths.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_https_routes import EgressDenied, checked_target
from potbot.tools.temporary import allocate_file

APPROVAL_TTL_SECONDS = 300
BROWSER_TTL_SECONDS = 600


@dataclass
class BrowserApproval:
    id: str
    session_id: str
    host: str
    expires_at: float
    revision: int = 0
    state: str = "pending"
    approved_session: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "browser.readonly_https",
            "host": self.host,
            "sessionId": self.session_id,
            "expiresAt": int(self.expires_at),
            "revision": self.revision,
            "state": self.state,
            "approvedSessionId": self.approved_session,
            "browserTtlSeconds": BROWSER_TTL_SECONDS,
        }


class BrowserStandingStore:
    """Operator-private, workspace/principal-bound exact-host opt-ins.

    This is deliberately separate from a guest-visible browser profile.
    A corrupt or unsafe store raises rather than providing any authority.
    """

    def __init__(self, path: Path, workspace: UUID, principal: UUID) -> None:
        self.path, self.workspace, self.principal = path, workspace, principal

    def _directory(self) -> None:
        parent = self.path.parent
        info = parent.lstat()
        if (
            parent.resolve(strict=True) != parent
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ScopeDeniedError(
                "Remembered browser approvals require a private operator directory"
            )

    def read(self) -> dict[str, dict[str, Any]]:
        self._directory()
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
                or not 0 < info.st_size <= 16_384
            ):
                raise ScopeDeniedError("Remembered browser approvals are not private")
            raw = stream.read(16_385)

        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError("Duplicate approval field")
            return result

        try:
            body = json.loads(raw, object_pairs_hook=unique)
            if (
                not isinstance(body, dict)
                or set(body) != {"profile", "workspace", "principal", "rules"}
                or body["profile"] != "potbot.browser-standing/v1"
                or body["workspace"] != str(self.workspace)
                or body["principal"] != str(self.principal)
                or not isinstance(body["rules"], list)
                or len(body["rules"]) > 32
            ):
                raise ValueError()
            result: dict[str, dict[str, Any]] = {}
            hosts: set[str] = set()
            for row in body["rules"]:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"id", "host", "revision"}
                    or not isinstance(row["id"], str)
                    or not re.fullmatch(r"[a-f0-9]{32}", row["id"])
                    or not isinstance(row["host"], str)
                    or type(row["revision"]) is not int
                    or row["revision"] != 0
                    or checked_target("https://" + row["host"] + "/", "GET")[0] != row["host"]
                    or row["host"] in hosts
                    or row["id"] in result
                ):
                    raise ValueError()
                result[row["id"]] = row
                hosts.add(row["host"])
            return result
        except (ValueError, TypeError, KeyError, EgressDenied) as exc:
            raise ScopeDeniedError("Remembered browser approval store invalid") from exc

    def write(self, rules: dict[str, dict[str, Any]]) -> None:
        self._directory()
        self.read()  # Refuse to replace malformed or unsafe prior state.
        body = {
            "profile": "potbot.browser-standing/v1",
            "workspace": str(self.workspace),
            "principal": str(self.principal),
            "rules": list(rules.values()),
        }
        fd, name = allocate_file(self.path.parent, prefix=".browser-standing-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(json.dumps(body, sort_keys=True).encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)


class BrowserApprovalInbox:
    def __init__(
        self,
        clock: Callable[[], float] = time.time,
        *,
        standing: BrowserStandingStore | None = None,
    ) -> None:
        self._clock = clock
        self._standing = standing
        self._lock = threading.RLock()
        self._rows: dict[str, BrowserApproval] = {}

    def _expire(self) -> None:
        for row in self._rows.values():
            if row.state == "pending" and row.expires_at <= self._clock():
                row.state = "expired"
                row.revision += 1

    def request(self, session: str, command: object) -> BrowserApproval | None:
        if not isinstance(command, dict) or command.get("op") != "navigate":
            return None
        url = command.get("url")
        if not isinstance(url, str):
            return None
        try:
            host, _ = checked_target(url, "GET")
        except EgressDenied:
            return None  # no requests for invalid, non-HTTPS or credential-bearing URLs
        with self._lock:
            self._expire()
            if any(
                r.session_id == session and r.host == host and r.state != "expired"
                for r in self._rows.values()
            ):
                return None
            if len(self._rows) >= 128:
                for old in list(self._rows):
                    if self._rows[old].state not in {"pending", "launching"}:
                        del self._rows[old]
                        break
            if len(self._rows) >= 128:
                return None
            row = BrowserApproval(uuid4().hex, session, host, self._clock() + APPROVAL_TTL_SECONDS)
            self._rows[row.id] = row
            if self._standing is not None:
                rules = self._standing.read()
                if any(rule["host"] == host for rule in rules.values()):
                    # Claim exactly once before returning to the caller. No old
                    # navigation is replayed and no credentials are forwarded.
                    row.state = "launching"
                    row.revision += 1
                    return row
            return None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            self._expire()
            return [r.public() for r in self._rows.values() if r.state == "pending"]

    def decide(self, identifier: str, revision: int, decision: str) -> BrowserApproval:
        if type(revision) is not int or decision not in {"approve", "approve_always", "decline"}:
            raise ScopeDeniedError("Invalid browser approval decision")
        with self._lock:
            self._expire()
            row = self._rows.get(identifier)
            if row is None or row.state != "pending" or row.revision != revision:
                raise StateMismatchError("Browser approval expired, stale or already decided")
            if decision == "approve_always":
                if self._standing is None:
                    raise ScopeDeniedError("Remembered approvals are unavailable")
                rules = self._standing.read()
                if not any(rule["host"] == row.host for rule in rules.values()):
                    if len(rules) >= 32:
                        raise ScopeDeniedError("Remembered approval limit reached")
                    rule_id = uuid4().hex
                    rules[rule_id] = {"id": rule_id, "host": row.host, "revision": 0}
                    self._standing.write(rules)
            row.revision += 1
            row.state = "declined" if decision == "decline" else "launching"
            return row

    def standing(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._standing.read().values()) if self._standing else []

    def revoke(self, identifier: str, revision: int) -> dict[str, Any]:
        with self._lock:
            if self._standing is None:
                raise ScopeDeniedError("Remembered approvals unavailable")
            rules = self._standing.read()
            row = rules.get(identifier)
            if row is None or type(revision) is not int or row["revision"] != revision:
                raise StateMismatchError("Remembered approval stale or absent")
            del rules[identifier]
            self._standing.write(rules)
            return {**row, "revision": revision + 1, "state": "revoked"}

    def finish(self, row: BrowserApproval, session: str | None) -> dict[str, Any]:
        with self._lock:
            if self._rows.get(row.id) is not row or row.state != "launching":
                raise StateMismatchError("Browser approval is not claimed")
            row.state = "approved" if session is not None else "indeterminate"
            row.approved_session = session
            row.revision += 1
            return row.public()
