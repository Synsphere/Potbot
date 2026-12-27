"""Separate, explicit operator consent for opaque native sign-in.

Trusted controller code only. Not an HTTP endpoint or an agent tool.
An old path-scoped approval cannot be submitted here.  The owner must see
the exact host-level scope and acknowledge that HTTPS paths and methods
cannot be inspected.  The launcher is bound to the request before display.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.connect_policy import ConnectPolicy
from potbot.tools.native_owner_browser import NativeOwnerGrant

_MODE = "owner-native-connect-v1"
_CONSENT = "approve-opaque-host-scope"
_TTL = 300
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class NativeOwnerScope:
    actor: WorkspaceContext
    session: UUID
    account: UUID
    task_sha256: str
    primary_host: str
    hosts: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.actor, WorkspaceContext)
            or type(self.session) is not UUID
            or type(self.account) is not UUID
            or type(self.task_sha256) is not str
            or not _DIGEST.fullmatch(self.task_sha256)
            or type(self.hosts) is not tuple
            or type(self.primary_host) is not str
            or self.primary_host not in self.hosts
        ):
            raise ScopeDeniedError("Invalid native owner scope")
        ConnectPolicy(self.hosts)

    def public(self) -> dict[str, Any]:
        return {
            "mode": _MODE,
            "workspaceId": str(self.actor.workspace_id),
            "sessionId": self.session.hex,
            "accountId": str(self.account),
            "taskSha256": self.task_sha256,
            "primaryHost": self.primary_host,
            "hosts": list(self.hosts),
            "tlsPort": 443,
            "ownerOnly": True,
            "opaqueTls": True,
            "pathAndMethodRestrictions": False,
            "remember": False,
            "agentAccess": False,
        }


@dataclass(slots=True)
class _Row:
    scope: NativeOwnerScope
    expires: float
    activate: Callable[[NativeOwnerGrant, Callable[[], bool]], None]
    cancel: Callable[[], None]
    revision: int = 0
    state: str = "pending"

    def view(self, identifier: str) -> dict[str, Any]:
        scope = self.scope.public()
        scope["expiresAt"] = self.expires
        scope["id"] = identifier
        digest = hashlib.sha256(
            json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return {**scope, "scopeSha256": digest, "revision": self.revision, "state": self.state}


class NativeOwnerApprovalInbox:
    """One-shot owner approval; actual qualified runtime still required.

    The trusted adapter must independently establish the authenticated owner
    and bind activation/cancellation to the exact exclusive display and
    gateway. No callback is registered from HTTP payloads or model output.
    Gateway expiry is independent; cancellation must revoke it even when
    the browser fails to terminate. No grant is exposed in a public response.
    """

    def __init__(self, owner: WorkspaceContext):
        self.owner = owner
        self._rows: dict[str, _Row] = {}
        self._lock = threading.RLock()

    def _check_owner(self, actor: WorkspaceContext) -> None:
        if actor != self.owner:
            raise ScopeDeniedError("Native owner approval requires authenticated owner")

    def _expire(self, row: _Row) -> None:
        if row.state in {"pending", "activating", "active"} and time.time() >= row.expires:
            row.state = "expired"
            row.revision += 1

    def request(
        self,
        scope: NativeOwnerScope,
        *,
        activate: Callable[[NativeOwnerGrant, Callable[[], bool]], None],
        cancel: Callable[[], None],
    ) -> dict[str, Any]:
        if type(scope) is not NativeOwnerScope:
            raise ScopeDeniedError("Distinct native owner scope required")
        self._check_owner(scope.actor)
        if not callable(activate) or not callable(cancel):
            raise ScopeDeniedError("Trusted native launch callbacks required")
        with self._lock:
            if len(self._rows) >= 64 or any(
                x.scope.session == scope.session for x in self._rows.values()
            ):
                raise StateMismatchError("Native owner session already used or inbox full")
            identifier = uuid4().hex
            row = _Row(scope, time.time() + _TTL, activate, cancel)
            self._rows[identifier] = row
            return row.view(identifier)

    def list(self, actor: WorkspaceContext) -> list[dict[str, Any]]:
        self._check_owner(actor)
        with self._lock:
            for row in self._rows.values():
                self._expire(row)
            return [
                r.view(k)
                for k, r in self._rows.items()
                if r.state in {"pending", "activating", "active"}
            ]

    def require_active_viewer(
        self,
        actor: WorkspaceContext,
        scope: NativeOwnerScope,
        identifier: str,
        revision: int,
        scope_sha256: str,
    ) -> None:
        """Independently verify the exact active, authenticated owner approval."""
        self._check_owner(actor)
        if (
            type(revision) is not int
            or type(identifier) is not str
            or not re.fullmatch(r"[0-9a-f]{32}", identifier)
            or type(scope_sha256) is not str
            or not _DIGEST.fullmatch(scope_sha256)
        ):
            raise ScopeDeniedError("Native owner viewer scope or revision invalid")
        with self._lock:
            row = self._rows.get(identifier)
            if row is not None:
                self._expire(row)
            if (
                row is None
                or row.scope != scope
                or row.state != "active"
                or row.revision != revision
                or row.view(identifier)["scopeSha256"] != scope_sha256
            ):
                raise ScopeDeniedError("Native owner viewer scope not active")

    def settle_lifecycle(self, scope: NativeOwnerScope, *, clean: bool) -> None:
        """Trusted runtime retirement only; never a receipt of account authentication."""
        self._check_owner(scope.actor)
        if type(clean) is not bool:
            raise ScopeDeniedError("Native owner settlement requires cleanup evidence")
        with self._lock:
            candidates = [r for r in self._rows.values() if r.scope == scope]
            if len(candidates) != 1:
                return
            row = candidates[0]
            if row.state in {"pending", "activating", "active", "revoked", "expired"}:
                if not clean:
                    row.state = "indeterminate"
                    row.revision += 1
                elif row.state in {"pending", "activating", "active"}:
                    row.state = "closed"
                    row.revision += 1

    def decide(
        self,
        actor: WorkspaceContext,
        identifier: str,
        revision: int,
        scope_sha256: str,
        decision: str,
    ) -> dict[str, Any]:
        self._check_owner(actor)
        if type(revision) is not int or decision not in {
            _CONSENT,
            "decline-native-owner",
            "revoke-native-owner",
        }:
            raise ScopeDeniedError("Explicit native owner decision required")
        with self._lock:
            row = self._rows.get(identifier)
            if row is None:
                raise StateMismatchError("Native owner approval absent")
            self._expire(row)
            if revision != row.revision or scope_sha256 != row.view(identifier)["scopeSha256"]:
                raise StateMismatchError("Native owner approval scope or revision changed")
            if decision == "revoke-native-owner":
                if row.state not in {"activating", "active"}:
                    raise StateMismatchError("Native owner approval not active")
                row.state = "revoked"
                row.revision += 1
            elif row.state != "pending":
                raise StateMismatchError("Native owner approval already decided")
            else:
                row.revision += 1
                row.state = "activating" if decision == _CONSENT else "declined"
                if row.state == "declined":
                    return row.view(identifier)
        if decision == "revoke-native-owner":
            try:
                row.cancel()
            except Exception:
                raise StateMismatchError("Native owner cleanup uncertain") from None
            with self._lock:
                return row.view(identifier)

        def still_approved() -> bool:
            with self._lock:
                self._expire(row)
                return row.state in {"activating", "active"}

        try:
            scope = row.scope
            if not still_approved():
                raise StateMismatchError("Native owner approval expired")
            grant = NativeOwnerGrant(scope.session, scope.primary_host, scope.hosts, row.expires)
            row.activate(grant, still_approved)
            with self._lock:
                if not still_approved():
                    raise StateMismatchError("Native owner approval changed during activation")
                row.state = "active"
                return row.view(identifier)
        except Exception:
            with self._lock:
                if row.state == "activating":
                    row.state = "indeterminate"
                    row.revision += 1
            try:
                row.cancel()
            except Exception:
                pass
            raise StateMismatchError("Native owner activation uncertain; do not replay") from None
