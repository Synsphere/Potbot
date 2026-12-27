"""Exclusive native owner viewer tickets and raw native Xpra binary relay.

A trusted lifecycle must be registered after its factory checks independent
qualification. No preparation endpoint, browser/agent inventory, cookie
access, or generic Xpra ticket can produce this viewer.
"""

from __future__ import annotations

import re
import secrets
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox
from potbot.tools.native_owner_lifecycle import NativeOwnerLifecycle


@dataclass(frozen=True, slots=True)
class _Ticket:
    lifecycle: NativeOwnerLifecycle = field(repr=False)
    owner: WorkspaceContext
    identifier: str
    revision: int
    digest: str
    expires: float


@dataclass(frozen=True, slots=True)
class NativeOwnerViewer:
    ticket: _Ticket = field(repr=False)
    connection: socket.socket = field(repr=False)


class NativeOwnerViewerAuthority:
    """Host-only registrations and one ticket/stream per active approval."""

    def __init__(
        self,
        inbox: NativeOwnerApprovalInbox,
        *,
        healthy: Callable[[], bool],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.inbox, self.owner, self._healthy, self._clock = inbox, inbox.owner, healthy, clock
        self._lock = threading.RLock()
        self._lifecycles: dict[str, NativeOwnerLifecycle] = {}
        self._issued: set[str] = set()
        self._nonces: set[str] = set()
        self._pending: dict[str, _Ticket] = {}
        self._closed = False

    def register(self, lifecycle: NativeOwnerLifecycle) -> dict:
        """Trusted host controller only; invokes the exact qualification gate."""
        with self._lock:
            if (
                self._closed
                or not self._healthy()
                or len(self._lifecycles) >= 64
                or not isinstance(lifecycle, NativeOwnerLifecycle)
                or lifecycle._inbox is not self.inbox
            ):
                raise ScopeDeniedError("Native owner lifecycle registration unavailable")
            row = lifecycle.request()
            self._lifecycles[row["id"]] = lifecycle
            return row

    def issue(
        self,
        actor: WorkspaceContext,
        identifier: str,
        revision: int,
        digest: str,
        nonce: str,
    ) -> dict:
        """Called only after the separate owner viewer proof has been verified."""
        if (
            actor != self.owner
            or type(identifier) is not str
            or not re.fullmatch(r"[a-f0-9]{32}", identifier)
            or type(revision) is not int
            or type(digest) is not str
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or type(nonce) is not str
            or not re.fullmatch(r"[a-f0-9]{32}", nonce)
        ):
            raise ScopeDeniedError("Native owner viewer scope malformed")
        with self._lock:
            life = self._lifecycles.get(identifier)
            if (
                self._closed
                or not self._healthy()
                or life is None
                or identifier in self._issued
                or nonce in self._nonces
                or not life.viewer_active(actor, identifier, revision, digest)
            ):
                raise ScopeDeniedError("Native owner viewer not active or already issued")
            self._issued.add(identifier)
            self._nonces.add(nonce)
            token = secrets.token_urlsafe(32)
            self._pending[token] = _Ticket(
                life, actor, identifier, revision, digest, self._clock() + 30
            )
            return {
                "approvalId": identifier,
                "workspaceId": str(actor.workspace_id),
                "revision": revision,
                "scopeSha256": digest,
                "ticket": token,
                "expiresInSeconds": 30,
                "transport": "xpra-native-binary",
                "ownerControl": True,
            }

    def consume(self, token: str) -> NativeOwnerViewer:
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ScopeDeniedError("Native owner viewer ticket invalid")
        with self._lock:
            ticket = self._pending.pop(token, None)
            if (
                ticket is None
                or self._closed
                or not self._healthy()
                or self._clock() >= ticket.expires
                or not ticket.lifecycle.viewer_active(
                    ticket.owner, ticket.identifier, ticket.revision, ticket.digest
                )
            ):
                raise ScopeDeniedError("Native owner viewer expired or invalid")
        try:
            connection = ticket.lifecycle.claim_viewer(
                ticket.owner, ticket.identifier, ticket.revision, ticket.digest
            )
        except Exception:
            ticket.lifecycle.cancel()
            raise StateMismatchError("Native owner viewer claim uncertain; do not replay") from None
        binding = NativeOwnerViewer(ticket, connection)
        if not self.still_live(binding):
            self.release(binding)
            raise ScopeDeniedError("Native owner viewer revoked during claim")
        return binding

    def still_live(self, viewer: NativeOwnerViewer) -> bool:
        ticket = viewer.ticket
        with self._lock:
            return (
                not self._closed
                and self._healthy()
                and self._lifecycles.get(ticket.identifier) is ticket.lifecycle
                and ticket.lifecycle.viewer_active(
                    ticket.owner, ticket.identifier, ticket.revision, ticket.digest
                )
            )

    def release(self, viewer: NativeOwnerViewer) -> None:
        # A closed native owner stream ends that scoped authorization. No
        # reconnect/replay or transfer of a partially authenticated profile.
        viewer.connection.close()
        viewer.ticket.lifecycle.cancel()

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._pending.clear()
            lifecycles = tuple(self._lifecycles.values())
        for lifecycle in lifecycles:
            try:
                lifecycle.cancel()
            except Exception:
                pass  # Retain the lifecycle's exact retirement fence.
