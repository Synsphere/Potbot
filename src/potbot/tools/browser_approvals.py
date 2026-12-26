"""Operator-reviewed, one-shot, session-scoped public HTTPS approvals.

An unavailable navigation may request review but never changes network policy.
Only the protected operator decision may create a new read-only browser. The
previous navigation is definitely undispatched and is not replayed. Requests
expire and disappear on operator restart; no credential or URL path is stored.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_https_routes import EgressDenied, checked_target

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


class BrowserApprovalInbox:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._rows: dict[str, BrowserApproval] = {}

    def _expire(self) -> None:
        for row in self._rows.values():
            if row.state == "pending" and row.expires_at <= self._clock():
                row.state = "expired"
                row.revision += 1

    def request(self, session: str, command: object) -> None:
        if not isinstance(command, dict) or command.get("op") != "navigate":
            return
        url = command.get("url")
        if not isinstance(url, str):
            return
        try:
            host, _ = checked_target(url, "GET")
        except EgressDenied:
            return  # no requests for invalid, non-HTTPS or credential-bearing URLs
        with self._lock:
            self._expire()
            if any(r.session_id == session and r.host == host for r in self._rows.values()):
                return
            if len(self._rows) >= 128:
                for old in list(self._rows):
                    if self._rows[old].state not in {"pending", "launching"}:
                        del self._rows[old]
                        break
            if len(self._rows) >= 128:
                return
            row = BrowserApproval(uuid4().hex, session, host, self._clock() + APPROVAL_TTL_SECONDS)
            self._rows[row.id] = row

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            self._expire()
            return [r.public() for r in self._rows.values() if r.state == "pending"]

    def decide(self, identifier: str, revision: int, decision: str) -> BrowserApproval:
        if type(revision) is not int or decision not in {"approve", "decline"}:
            raise ScopeDeniedError("Invalid browser approval decision")
        with self._lock:
            self._expire()
            row = self._rows.get(identifier)
            if row is None or row.state != "pending" or row.revision != revision:
                raise StateMismatchError("Browser approval expired, stale or already decided")
            row.revision += 1
            row.state = "launching" if decision == "approve" else "declined"
            return row

    def finish(self, row: BrowserApproval, session: str | None) -> dict[str, Any]:
        with self._lock:
            if self._rows.get(row.id) is not row or row.state != "launching":
                raise StateMismatchError("Browser approval is not claimed")
            row.state = "approved" if session is not None else "indeterminate"
            row.approved_session = session
            row.revision += 1
            return row.public()
