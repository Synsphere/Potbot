"""Operator-owned, per-Xpra-session exclusive browser command reservations.

Tokens never appear in agent prompts, SYN values or public inventories. This is
process-local admission: an Xpra supervisor owns one coordinator, and restarts
terminate its browsers. No wall-clock stale lease is silently transferred.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID, uuid4

from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError


@dataclass(frozen=True, slots=True)
class BrowserLease:
    workspace_id: UUID
    session_id: str
    owner_kind: str
    owner_id: UUID
    token: str
    generation: int
    expires_at: float

    def public(self) -> dict[str, object]:
        return {
            "sessionId": self.session_id,
            "reserved": True,
            "holder": self.owner_kind,
            "generation": self.generation,
            "expiresInSeconds": max(0, int(self.expires_at - time.monotonic())),
        }


@dataclass(frozen=True, slots=True)
class _PrivateSignIn:
    identifier: UUID
    grant: object
    generation: int
    still_granted: Callable[[], bool]


@dataclass(slots=True)
class _State:
    lease: BrowserLease
    inflight: int = 0
    fenced: bool = False
    private_sign_in: _PrivateSignIn | None = None
    private_viewer: UUID | None = None
    pending_signin_request: UUID | None = None


class BrowserSessionCoordinator:
    """Exclusive per-session reservations, never equivalent to OS process isolation.

    Human Xpra input requires an independently brokered input policy. This
    controls all machine RPC paths admitted through XpraApplicationSupervisor.
    """

    def __init__(
        self,
        workspace_id: UUID,
        principal_id: UUID,
        *,
        clock: Callable[[], float] = time.monotonic,
        maximum: int = 12,
    ) -> None:
        if not isinstance(workspace_id, UUID) or not isinstance(principal_id, UUID):
            raise InvalidInputError("browser reservations need operator workspace identity")
        if not 1 <= maximum <= 32 or not callable(clock):
            raise InvalidInputError("invalid browser reservation configuration")
        self.workspace_id, self.principal_id = workspace_id, principal_id
        self._clock = clock
        self._max = maximum
        self._lock = threading.RLock()
        self._slots: dict[str, _State] = {}
        self._views: dict[str, set[UUID]] = {}
        self._view_changed = threading.Condition(self._lock)
        self._generation: dict[str, int] = {}
        # Remember the authenticated holder after a voluntary release. A live
        # Chromium profile can contain its cookies, DOM and browsing history.
        # Another agent must start a NEW browser, even after the old token is released.
        self._last_holder: dict[str, tuple[str, UUID]] = {}

    def _session(self, session: str) -> None:
        import re

        if not isinstance(session, str) or re.fullmatch(r"[0-9a-f]{32}", session) is None:
            raise InvalidInputError("invalid controlled browser session ID")

    def _live(self, state: _State) -> None:
        if state.fenced or self._clock() >= state.lease.expires_at:
            state.fenced = True
            raise StateMismatchError("browser reservation expired or fenced; terminate/reconcile")

    def reserve(
        self, session: str, *, owner_kind: str, owner_id: UUID, ttl_seconds: int = 60
    ) -> BrowserLease:
        self._session(session)
        if (
            owner_kind not in {"operator", "agent"}
            or not isinstance(owner_id, UUID)
            or (type(ttl_seconds) is not int or not 20 <= ttl_seconds <= 300)
        ):
            raise ScopeDeniedError(
                "browser reservation requires operator-approved identity and TTL"
            )
        if owner_kind == "operator" and owner_id != self.principal_id:
            raise ScopeDeniedError("operator browser reservation belongs to another principal")
        with self._lock:
            if session in self._slots:
                # Even an expired reservation is NEVER silently stolen: the
                # prior browser may have run a click after the controller lost contact.
                self._live(self._slots[session])
                raise StateMismatchError("browser is already reserved")
            previous = self._last_holder.get(session)
            if previous is not None and previous != (owner_kind, owner_id):
                raise ScopeDeniedError(
                    "browser profile cannot transfer to another owner before termination"
                )
            if len(self._slots) >= self._max:
                raise StateMismatchError("browser reservation capacity reached")
            generation = self._generation.get(session, 0) + 1
            self._generation[session] = generation
            lease = BrowserLease(
                self.workspace_id,
                session,
                owner_kind,
                owner_id,
                secrets.token_urlsafe(32),
                generation,
                self._clock() + ttl_seconds,
            )
            self._slots[session] = _State(lease)
            self._last_holder[session] = (owner_kind, owner_id)
            return lease

    def _require(
        self, session: str, token: str, owner_kind: str | None = None, owner_id: UUID | None = None
    ) -> _State:
        self._session(session)
        if not isinstance(token, str) or not 32 <= len(token) <= 128:
            raise ScopeDeniedError("browser reservation token unavailable")
        state = self._slots.get(session)
        # Verify exact owner + session + generation token. Never accept a token
        # from a different browser (even in the same workspace).
        if (
            state is None
            or not secrets.compare_digest(state.lease.token, token)
            or (owner_kind is not None and state.lease.owner_kind != owner_kind)
            or (owner_id is not None and state.lease.owner_id != owner_id)
        ):
            raise ScopeDeniedError("browser reservation owner or token mismatch")
        self._live(state)
        return state

    def renew(
        self,
        session: str,
        token: str,
        ttl_seconds: int = 60,
        *,
        owner_kind: str | None = None,
        owner_id: UUID | None = None,
    ) -> BrowserLease:
        if type(ttl_seconds) is not int or not 20 <= ttl_seconds <= 300:
            raise InvalidInputError("invalid browser renewal TTL")
        with self._lock:
            state = self._require(session, token, owner_kind, owner_id)
            old = state.lease
            state.lease = BrowserLease(
                old.workspace_id,
                old.session_id,
                old.owner_kind,
                old.owner_id,
                old.token,
                old.generation,
                self._clock() + ttl_seconds,
            )
            return state.lease

    def release(
        self,
        session: str,
        token: str,
        *,
        owner_kind: str | None = None,
        owner_id: UUID | None = None,
    ) -> None:
        with self._lock:
            state = self._require(session, token, owner_kind, owner_id)
            if state.private_sign_in is not None or state.pending_signin_request is not None:
                raise ScopeDeniedError("private sign-in must be reconciled before lease release")
            if state.inflight:
                raise StateMismatchError("cannot release a browser while its command is in flight")
            del self._slots[session]

    def projection(self, session: str) -> dict[str, object]:
        self._session(session)
        with self._lock:
            state = self._slots.get(session)
            if state is None:
                return {"sessionId": session, "reserved": False, "fenced": False}
            return {
                **state.lease.public(),
                "fenced": state.fenced or self._clock() >= state.lease.expires_at,
                "inflight": state.inflight,
            }

    @contextmanager
    def operation(
        self,
        session: str,
        token: str,
        *,
        owner_kind: str | None = None,
        owner_id: UUID | None = None,
    ) -> Iterator[BrowserLease]:
        with self._lock:
            state = self._require(session, token, owner_kind, owner_id)
            if state.private_sign_in is not None or state.pending_signin_request is not None:
                # Scope denial is known undispatched. Do not terminate an
                # active sign-in merely because a sleeping agent polls.
                raise ScopeDeniedError("browser is paused for private operator sign-in")
            if state.inflight:
                raise StateMismatchError("concurrent command on the same browser is denied")
            state.inflight = 1
            lease = state.lease
        try:
            yield lease
        finally:
            with self._lock:
                state.inflight = 0
                if self._clock() >= state.lease.expires_at:
                    state.fenced = True

    def ordinary_view_allowed(self, session: str) -> bool:
        self._session(session)
        with self._lock:
            state = self._slots.get(session)
            if state is None:
                return True
            return (
                state.private_sign_in is None
                and not state.fenced
                and self._clock() < state.lease.expires_at
            )

    def open_ordinary_view(self, session: str) -> UUID:
        """Register a relay before connecting its upstream socket."""
        with self._view_changed:
            if not self.ordinary_view_allowed(session):
                raise ScopeDeniedError("ordinary Xpra viewing is paused")
            if sum(len(views) for views in self._views.values()) >= 128:
                raise ScopeDeniedError("ordinary Xpra viewer capacity reached")
            identifier = uuid4()
            self._views.setdefault(session, set()).add(identifier)
            return identifier

    def ordinary_view_live(self, session: str, viewer: UUID) -> bool:
        with self._lock:
            return viewer in self._views.get(session, set()) and self.ordinary_view_allowed(session)

    def close_ordinary_view(self, session: str, viewer: UUID) -> None:
        """Called only by trusted relay after both transports have closed."""
        with self._view_changed:
            viewers = self._views.get(session)
            if viewers is not None:
                viewers.discard(viewer)
                if not viewers:
                    self._views.pop(session)
            self._view_changed.notify_all()

    def wait_private_views_drained(
        self, session: str, handoff: UUID, *, seconds: float = 12
    ) -> None:
        """Do not start credentials UI while any prior ordinary viewer may see it."""
        with self._view_changed:
            if not self._view_changed.wait_for(
                lambda: not self._views.get(session), timeout=seconds
            ):
                raise ScopeDeniedError("ordinary Xpra viewers have not confirmed closure")
            state = self._slots.get(session)
            if state is None:
                raise ScopeDeniedError("private sign-in browser retired")
            self._live(state)
            self._require_private(state, handoff)

    def mark_pending_signin_request(
        self,
        session: str,
        token: str,
        *,
        agent_id: UUID,
        request_id: UUID,
    ) -> None:
        with self._lock:
            state = self._require(session, token, "agent", agent_id)
            if (
                not isinstance(request_id, UUID)
                or state.inflight
                or state.private_sign_in is not None
                or state.pending_signin_request is not None
            ):
                raise ScopeDeniedError("private sign-in already pending or command in flight")
            state.pending_signin_request = request_id

    def begin_private_sign_in(
        self,
        session: str,
        token: str,
        *,
        agent_id: UUID,
        grant: object,
        still_granted: Callable[[], bool],
        request_id: UUID | None = None,
    ) -> UUID:
        """Host-only handoff admission; does not confer Xpra input or egress."""
        from potbot.controller.browser_login import LoginGrant

        if (
            not isinstance(grant, LoginGrant)
            or grant.session != session
            or grant.actor.workspace_id != self.workspace_id
            or grant.actor.principal_id != self.principal_id
            or time.time() >= grant.expires_unix
            or not callable(still_granted)
        ):
            raise ScopeDeniedError("private sign-in grant scope mismatch")
        with self._lock:
            state = self._require(session, token, "agent", agent_id)
            if (
                state.inflight
                or state.private_sign_in is not None
                or (
                    state.pending_signin_request is not None
                    and state.pending_signin_request != request_id
                )
            ):
                raise ScopeDeniedError("browser cannot enter a second or unapproved sign-in")
            try:
                allowed = still_granted() is True
            except Exception:
                allowed = False
            if not allowed:
                raise ScopeDeniedError("private sign-in grant unavailable")
            state.pending_signin_request = None
            state.private_sign_in = _PrivateSignIn(
                uuid4(), grant, state.lease.generation, still_granted
            )
            return state.private_sign_in.identifier

    def _require_private(self, state: _State, handoff: UUID) -> None:
        from potbot.controller.browser_login import LoginGrant

        pending = state.private_sign_in
        try:
            valid = (
                pending is not None
                and pending.identifier == handoff
                and pending.generation == state.lease.generation
                and isinstance(pending.grant, LoginGrant)
                and time.time() < pending.grant.expires_unix
                and pending.still_granted() is True
            )
        except Exception:
            valid = False
        if not valid:
            raise ScopeDeniedError("private sign-in authority unavailable")

    @contextmanager
    def private_operation(
        self, session: str, token: str, handoff: UUID, *, agent_id: UUID
    ) -> Iterator[BrowserLease]:
        """Trusted host-only private login RPC, never an ordinary agent command."""
        with self._lock:
            state = self._require(session, token, "agent", agent_id)
            self._require_private(state, handoff)
            if state.inflight or self._views.get(session):
                raise ScopeDeniedError("private sign-in awaits ordinary viewer closure")
            state.inflight = 1
            lease = state.lease
        try:
            yield lease
        finally:
            with self._lock:
                state.inflight = 0
                if self._clock() >= state.lease.expires_at:
                    state.fenced = True

    def require_private_inflight(self, lease: BrowserLease, handoff: UUID) -> None:
        with self._lock:
            self.require_inflight(lease)
            state = self._require(lease.session_id, lease.token, "agent", lease.owner_id)
            self._require_private(state, handoff)

    def require_private_grant(self, lease: BrowserLease, handoff: UUID, grant: object) -> None:
        with self._lock:
            self.require_private_inflight(lease, handoff)
            state = self._slots[lease.session_id]
            if state.private_sign_in is None or state.private_sign_in.grant != grant:
                raise ScopeDeniedError("authenticated transport belongs to another login")

    def private_sign_in_allowed(
        self, session: str, handoff: UUID, *, principal_id: UUID, current_origin: str
    ) -> bool:
        """For a trusted per-window input broker, not a public or Cog operation."""
        from potbot.controller.browser_login import LoginGrant, exact_origin

        try:
            with self._lock:
                state = self._slots.get(session)
                if state is None or principal_id != self.principal_id:
                    return False
                self._live(state)
                pending = state.private_sign_in
                if pending is None or pending.identifier != handoff:
                    return False
                grant = pending.grant
                return (
                    isinstance(grant, LoginGrant)
                    and pending.generation == state.lease.generation
                    and not self._views.get(session)
                    and time.time() < grant.expires_unix
                    and exact_origin(current_origin, document=True) == grant.origin
                    and pending.still_granted() is True
                )
        except Exception:
            return False

    def open_private_view(
        self,
        session: str,
        token: str,
        handoff: UUID,
        *,
        agent_id: UUID,
        principal_id: UUID,
        current_origin: str,
    ) -> UUID:
        """Register at most one owner-only relay for this private handoff."""
        with self._lock:
            state = self._require(session, token, "agent", agent_id)
            if state.private_viewer is not None or not self.private_sign_in_allowed(
                session, handoff, principal_id=principal_id, current_origin=current_origin
            ):
                raise ScopeDeniedError("private Xpra view unavailable")
            state.private_viewer = uuid4()
            return state.private_viewer

    @contextmanager
    def private_input_operation(
        self,
        session: str,
        token: str,
        handoff: UUID,
        viewer: UUID,
        *,
        agent_id: UUID,
        principal_id: UUID,
        current_origin: str,
    ) -> Iterator[BrowserLease]:
        """Reserve direct owner-only input, never signed/model browser RPC."""
        with self._lock:
            state = self._require(session, token, "agent", agent_id)
            if (
                state.inflight
                or state.private_viewer != viewer
                or not self.private_sign_in_allowed(
                    session, handoff, principal_id=principal_id, current_origin=current_origin
                )
            ):
                raise ScopeDeniedError("private input requires the active owner viewer")
            state.inflight = 1
            lease = state.lease
        try:
            yield lease
        finally:
            with self._lock:
                state.inflight = 0
                if self._clock() >= state.lease.expires_at:
                    state.fenced = True

    def require_private_input_inflight(
        self, lease: BrowserLease, handoff: UUID, viewer: UUID
    ) -> None:
        with self._lock:
            self.require_private_inflight(lease, handoff)
            state = self._slots[lease.session_id]
            if state.private_viewer != viewer:
                raise ScopeDeniedError("private viewer disconnected during input")

    def private_view_live(
        self,
        session: str,
        handoff: UUID,
        viewer: UUID,
        *,
        principal_id: UUID,
        current_origin: str,
    ) -> bool:
        with self._lock:
            state = self._slots.get(session)
            return (
                state is not None
                and state.private_viewer == viewer
                and self.private_sign_in_allowed(
                    session, handoff, principal_id=principal_id, current_origin=current_origin
                )
            )

    def close_private_view(self, session: str, handoff: UUID, viewer: UUID) -> None:
        """Only relay close acknowledgement; expired/revoked grants may close."""
        with self._lock:
            state = self._slots.get(session)
            if (
                state is not None
                and state.private_sign_in is not None
                and state.private_sign_in.identifier == handoff
                and state.private_viewer == viewer
            ):
                state.private_viewer = None

    def complete_private_sign_in(
        self,
        session: str,
        handoff: UUID,
        *,
        principal_id: UUID,
        current_origin: Callable[[], str],
        independently_verified: Callable[[], bool],
        private_input_closed: Callable[[], bool],
    ) -> None:
        """Resume only original agent after host verification and input closure.

        The callbacks are installed by the trusted host, never from the model
        or an HTTP request. Verification must attest the exact account/task
        and same session without reading credentials into ordinary evidence.
        """
        with self._lock:
            state = self._slots.get(session)
            if state is None or state.private_viewer is not None or state.inflight:
                raise ScopeDeniedError("private sign-in still has an open viewer or command")
        try:
            allowed = (
                self.private_sign_in_allowed(
                    session, handoff, principal_id=principal_id, current_origin=current_origin()
                )
                and private_input_closed() is True
                and independently_verified() is True
                and private_input_closed() is True
            )
            final_origin = current_origin() if allowed else ""
        except Exception:
            allowed = False
            final_origin = ""
        with self._lock:
            state = self._slots.get(session)
            if (
                not allowed
                or state is None
                or state.inflight
                or state.private_viewer is not None
                or not self.private_sign_in_allowed(
                    session, handoff, principal_id=principal_id, current_origin=final_origin
                )
            ):
                raise ScopeDeniedError("private sign-in remains unresolved")
            state.private_sign_in = None

    def cancel_private_sign_in(self, session: str, handoff: UUID, *, principal_id: UUID) -> None:
        """Preserve the fence; terminate/reconcile rather than reuse uncertain state."""
        with self._lock:
            state = self._slots.get(session)
            if (
                principal_id != self.principal_id
                or state is None
                or state.private_sign_in is None
                or state.private_sign_in.identifier != handoff
            ):
                raise ScopeDeniedError("private sign-in cancellation scope mismatch")
            state.fenced = True

    def require_fence_owner(self, session: str, token: str, agent_id: UUID) -> None:
        """Authenticate a termination, even if the exact reservation has expired."""
        self._session(session)
        with self._lock:
            state = self._slots.get(session)
            if (
                not isinstance(token, str)
                or not 32 <= len(token) <= 128
                or not isinstance(agent_id, UUID)
                or state is None
                or state.lease.owner_kind != "agent"
                or state.lease.owner_id != agent_id
                or not secrets.compare_digest(state.lease.token, token)
            ):
                raise ScopeDeniedError("browser fence reservation mismatch")
            state.fenced = True

    def fence(self, session: str) -> None:
        self._session(session)
        with self._lock:
            state = self._slots.get(session)
            if state is not None:
                state.fenced = True

    def require_inflight(self, lease: BrowserLease) -> None:
        """Recheck the reservation before using a delayed command or result."""
        with self._lock:
            state = self._require(lease.session_id, lease.token, lease.owner_kind, lease.owner_id)
            if state.lease.generation != lease.generation or state.inflight != 1:
                raise StateMismatchError("browser reservation changed during the command")

    def retired(self, session: str, *, process_stopped: bool) -> None:
        """Reconcile only after the operator observes actual process termination."""
        self._session(session)
        if process_stopped is not True:
            raise StateMismatchError("cannot clear browser reservation before process stops")
        with self._lock:
            state = self._slots.get(session)
            if state is not None and state.inflight:
                raise StateMismatchError("browser command remains in flight")
            self._slots.pop(session, None)
            self._last_holder.pop(session, None)
            self._views.pop(session, None)
            self._view_changed.notify_all()
