"""Host-only private authentication requests, separate from public host rules."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from potbot.controller.browser_login import AuthenticatedTransportGrant, LoginGrant, exact_origin
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_https_routes import AuthenticatedHTTPSPolicy, EgressDenied


@dataclass(slots=True)
class _Request:
    identifier: UUID
    actor: WorkspaceContext
    agent: UUID
    session: str
    origin: str
    account: UUID
    task_sha: str
    post_paths: tuple[str, ...]
    max_posts: int
    read_after: bool
    deadline: float
    activate: Callable = field(repr=False)
    cancel: Callable = field(repr=False)
    open_window: Callable | None = field(default=None, repr=False)
    state: str = "pending"
    revision: int = 0
    identity_provider: str | None = None

    def public(self) -> dict:
        return {
            "id": self.identifier.hex,
            "kind": "browser.private_signin",
            "agentId": str(self.agent),
            "sessionId": self.session,
            "origin": self.origin,
            "accountId": str(self.account),
            "taskSha256": self.task_sha,
            "postPaths": list(self.post_paths),
            "maxPosts": self.max_posts,
            "readAfterSignIn": self.read_after,
            "expiresAt": int(self.deadline),
            "state": self.state,
            "revision": self.revision,
            **({"identityProvider": self.identity_provider} if self.identity_provider else {}),
        }


class PrivateSignInInbox:
    """A request has no credential/network authority until exact owner decision.

    Callbacks are registered by the trusted host, never from HTTP or a model.
    The actual login and authenticated network grants are minted after approval.
    """

    def __init__(self, workspace: UUID, principal: UUID) -> None:
        self.workspace, self.principal = workspace, principal
        self._lock = threading.RLock()
        self._rows: dict[str, _Request] = {}

    def _expire(self, row):
        if row.state in {"pending", "activating", "active"} and time.time() >= row.deadline:
            row.state = "expired"
            row.revision += 1

    def request(
        self,
        *,
        actor: WorkspaceContext,
        agent: UUID,
        session: str,
        origin: str,
        account: UUID,
        task_sha: str,
        post_paths: tuple[str, ...],
        max_posts: int,
        read_after: bool,
        activate: Callable,
        cancel: Callable,
        on_pending: Callable | None = None,
        open_window: Callable | None = None,
        identity_provider: str | None = None,
    ) -> dict:
        if (
            actor != WorkspaceContext(self.workspace, self.principal)
            or not isinstance(agent, UUID)
            or not isinstance(account, UUID)
            or not re.fullmatch(r"[a-f0-9]{32}", session)
            or not re.fullmatch(r"[a-f0-9]{64}", task_sha)
            or type(read_after) is not bool
            or not callable(activate)
            or not callable(cancel)
        ):
            raise ScopeDeniedError("invalid private sign-in request")
        exact_origin(origin)
        deadline = time.time() + 300
        try:
            AuthenticatedHTTPSPolicy(
                origin,
                post_paths=post_paths,
                max_posts=max_posts,
                expires_unix=deadline,
                identity_provider=identity_provider,
            )
        except (EgressDenied, TypeError, ValueError):
            raise ScopeDeniedError("invalid requested authenticated HTTPS scope") from None
        with self._lock:
            for row in self._rows.values():
                self._expire(row)
                if row.session == session and row.state in {"pending", "activating", "active"}:
                    raise StateMismatchError("private sign-in request already exists")
            if len(self._rows) >= 64:
                raise ScopeDeniedError("private sign-in inbox capacity reached")
            row = _Request(
                uuid4(),
                actor,
                agent,
                session,
                origin,
                account,
                task_sha,
                post_paths,
                max_posts,
                read_after,
                deadline,
                activate,
                cancel,
                open_window,
                identity_provider=identity_provider,
            )
            if on_pending is not None:
                on_pending(row.identifier)
            self._rows[row.identifier.hex] = row
            return row.public()

    def list(self) -> list[dict]:
        with self._lock:
            for row in self._rows.values():
                self._expire(row)
            return [
                row.public()
                for row in self._rows.values()
                if row.state in {"pending", "activating", "active"}
            ]

    def open_private_window(self, identifier: str, revision: int, authority) -> dict:
        """Consume this exact owner decision before issuing a fresh stream ticket."""
        with self._lock:
            row = self._rows.get(identifier)
            if row is None:
                raise StateMismatchError("private sign-in request absent")
            self._expire(row)
            if (
                type(revision) is not int
                or row.revision != revision
                or row.state != "active"
                or row.open_window is None
            ):
                raise StateMismatchError("private window not admitted")
            row.revision += 1
        ticket = row.open_window(authority)
        with self._lock:
            self._expire(row)
            if row.state != "active" or row.revision != revision + 1:
                raise StateMismatchError("private window approval changed")
            return {
                "approvalId": row.identifier.hex,
                "revision": row.revision,
                "agentId": str(row.agent),
                "sessionId": row.session,
                "origin": row.origin,
                **ticket,
            }

    def decide(self, identifier: str, revision: int, decision: str) -> dict:
        if type(revision) is not int or decision not in {
            "signin_approve",
            "signin_decline",
            "signin_revoke",
        }:
            raise ScopeDeniedError("invalid private sign-in decision")
        with self._lock:
            row = self._rows.get(identifier)
            if row is None:
                raise StateMismatchError("private sign-in request absent")
            self._expire(row)
            if row.revision != revision:
                raise StateMismatchError("private sign-in decision stale")
            if decision == "signin_revoke":
                if row.state not in {"active", "activating"}:
                    raise StateMismatchError("private sign-in not active")
                row.state = "revoked"
                row.revision += 1
            elif row.state == "pending":
                row.state = "activating" if decision == "signin_approve" else "declined"
                row.revision += 1
                if decision == "signin_decline":
                    return row.public()
            else:
                raise StateMismatchError("private sign-in request already decided")
        if decision == "signin_revoke":
            try:
                row.cancel()
            except Exception:
                # Authority is revoked even if the process cannot confirm stop.
                raise StateMismatchError("private sign-in revocation cleanup uncertain") from None
            return row.public()

        def still_approved():
            with self._lock:
                self._expire(row)
                return row.state in {"activating", "active"}

        try:
            login = LoginGrant(
                uuid4(),
                row.actor,
                row.session,
                row.origin,
                row.account,
                row.task_sha,
                row.deadline,
                ("passkey", "browser_vault", "native_keystore"),
            )
            approval = AuthenticatedTransportGrant(
                row.identifier,
                login,
                row.post_paths,
                row.max_posts,
                row.deadline,
                row.read_after,
                row.identity_provider,
            )
            row.activate(login, approval, still_approved)
            with self._lock:
                if not still_approved():
                    raise StateMismatchError("private sign-in approval expired during activation")
                row.state = "active"
                return row.public()
        except Exception:
            with self._lock:
                if row.state == "activating":
                    row.state = "indeterminate"
            try:
                row.cancel()
            except Exception:
                pass
            raise StateMismatchError(
                "private sign-in activation indeterminate; do not replay"
            ) from None
