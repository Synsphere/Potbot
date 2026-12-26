"""S41: operator-only, per-agent Xpra streaming tickets.

This authority never creates an X server or grants an agent a new browser.
It observes a previously admitted agent browser, binds a one-use ticket to the
actual private AF_UNIX protocol socket inode, and revalidates both at redemption.
No Xauthority, PID, path, agent reservation token or host socket is returned to
HTTP clients. Invalid/expired tickets must not be retried automatically.
"""

from __future__ import annotations

import re
import secrets
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)

_ID = re.compile(r"[0-9a-f]{32}\Z")
_TICKET = re.compile(r"[A-Za-z0-9_-]{43}\Z")


@dataclass(frozen=True, slots=True)
class _PrivateScope:
    handoff: UUID
    principal: UUID
    lease_token: str = field(repr=False)

    def kwargs(self) -> dict[str, Any]:
        return {
            "handoff": self.handoff,
            "principal_id": self.principal,
            "lease_token": self.lease_token,
        }


@dataclass(frozen=True, slots=True)
class AgentStreamBinding:
    agent_id: UUID
    session_id: str
    socket: Path
    device: int
    inode: int
    created_ns: int
    viewer: UUID | None = None
    private: _PrivateScope | None = field(default=None, repr=False)
    input_token: str | None = field(default=None, repr=False)
    owner_control: bool = False


@dataclass(frozen=True, slots=True)
class _Pending:
    expires_at: float
    agent_id: UUID
    session_id: str
    device: int
    inode: int
    created_ns: int
    private: _PrivateScope | None = field(default=None, repr=False)
    input_token: str | None = field(default=None, repr=False)
    owner_control: bool = False


class AgentXpraTicketAuthority:
    """Bounded one-use admission for human read-only views, not a control API."""

    def __init__(
        self,
        server: Any,
        apps: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
        lifetime: int = 30,
        maximum: int = 64,
    ) -> None:
        if not hasattr(server, "workspace_id") or not isinstance(server.workspace_id, UUID):
            raise InvalidInputError("agent stream authority requires an owning workspace")
        if not isinstance(apps.workspace_id, UUID) or apps.workspace_id != server.workspace_id:
            raise ScopeDeniedError("agent stream supervisor differs from Xpra workspace")
        if getattr(apps, "agent_displays", None) is None or server.readonly_mode is not True:
            raise CapabilityUnavailableError(
                "agent streams require private Xpra and readonly operator mode"
            )
        if not callable(clock) or not 1 <= lifetime <= 60 or not 1 <= maximum <= 128:
            raise InvalidInputError("agent Xpra ticket bounds invalid")
        self.server, self.apps, self.clock = server, apps, clock
        self.lifetime, self.maximum = lifetime, maximum
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}
        self._private_inputs: dict[str, AgentStreamBinding] = {}

    def inventory(self) -> dict[str, object]:
        # Independently admitted service. This intentionally does not give
        # browser commands, agent reservations or agent-launch capability.
        self.server.environment()
        return {
            "workspaceId": str(self.server.workspace_id),
            "sessions": self.apps.agent_display_inventory(),
            "viewOnly": True,
        }

    def _binding(
        self, agent_id: UUID, session_id: str, private: _PrivateScope | None = None
    ) -> AgentStreamBinding:
        if (
            not isinstance(agent_id, UUID)
            or not isinstance(session_id, str)
            or not _ID.fullmatch(session_id)
        ):
            raise InvalidInputError("invalid agent display identity")
        self.server.environment()
        owner_control = False
        if private is None:
            socket = self.apps.agent_stream_socket(agent_id, session_id)
        else:
            socket, _ = self.apps.private_agent_stream_socket(
                agent_id, session_id, **private.kwargs()
            )
            control = getattr(self.apps, "private_native_control", None)
            owner_control = (
                callable(control) and control(agent_id, session_id, **private.kwargs()) is True
            )
        if not isinstance(socket, Path) or socket.is_symlink():
            raise ScopeDeniedError("private Xpra protocol socket identity changed")
        info = socket.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != self._uid():
            raise ScopeDeniedError("private Xpra protocol socket is not operator-owned")
        return AgentStreamBinding(
            agent_id,
            session_id,
            socket,
            info.st_dev,
            info.st_ino,
            info.st_ctime_ns,
            private=private,
            owner_control=owner_control,
        )

    @staticmethod
    def _uid() -> int:
        import os

        return os.getuid()

    def issue(self, agent_id: UUID, session_id: str) -> dict[str, object]:
        return self._issue(agent_id, session_id, None)

    def issue_private(
        self,
        agent_id: UUID,
        session_id: str,
        *,
        handoff: UUID,
        principal_id: UUID,
        lease_token: str,
    ) -> dict[str, object]:
        """Trusted host UI issuer only, never ordinary inventory/ticket API.

        The host must already have an approved, drained private handoff. The
        original reservation stays with the agent; the owner-only view cannot
        make browser RPCs or grant additional egress.
        """
        if (
            not isinstance(handoff, UUID)
            or not isinstance(principal_id, UUID)
            or principal_id != self.apps.principal_id
            or not isinstance(lease_token, str)
            or not 32 <= len(lease_token) <= 128
        ):
            raise ScopeDeniedError("private Xpra ticket is outside operator scope")
        return self._issue(agent_id, session_id, _PrivateScope(handoff, principal_id, lease_token))

    def _issue(
        self, agent_id: UUID, session_id: str, private: _PrivateScope | None
    ) -> dict[str, object]:
        candidate = self._binding(agent_id, session_id, private)
        with self._lock:
            now = self.clock()
            self._pending = {k: v for k, v in self._pending.items() if v.expires_at > now}
            if len(self._pending) >= self.maximum:
                raise CapabilityUnavailableError("agent display ticket capacity reached")
            ticket = secrets.token_urlsafe(32)
            input_token = secrets.token_urlsafe(32) if private else None
            self._pending[ticket] = _Pending(
                now + self.lifetime,
                agent_id,
                session_id,
                candidate.device,
                candidate.inode,
                candidate.created_ns,
                private,
                input_token,
                candidate.owner_control,
            )
        return {
            "workspaceId": str(self.server.workspace_id),
            "ticket": ticket,
            "expiresInSeconds": self.lifetime,
            "transport": "xpra-native-binary",
            "viewOnly": not candidate.owner_control,
            **({"privateSignIn": True, "inputToken": input_token} if private is not None else {}),
        }

    def consume(self, ticket: str) -> AgentStreamBinding:
        if not isinstance(ticket, str) or not _TICKET.fullmatch(ticket):
            raise ScopeDeniedError("agent Xpra ticket is invalid")
        # Consume before checking anything else; failure never restores ticket.
        with self._lock:
            value = self._pending.pop(ticket, None)
        if value is None or self.clock() >= value.expires_at:
            raise ScopeDeniedError("agent Xpra ticket expired or already used")
        current = self._binding(value.agent_id, value.session_id, value.private)
        if current.owner_control != value.owner_control or (
            current.device,
            current.inode,
            current.created_ns,
        ) != (
            value.device,
            value.inode,
            value.created_ns,
        ):
            raise ScopeDeniedError("private Xpra socket changed after ticket issuance")
        # Admission is atomic with the supervisor's private sign-in pause.
        if value.private is None:
            viewer = self.apps.register_agent_stream(value.agent_id, value.session_id)
        else:
            viewer = self.apps.register_private_agent_stream(
                value.agent_id, value.session_id, **value.private.kwargs()
            )
        return replace(current, viewer=viewer, input_token=value.input_token)

    def activate_input(self, binding: AgentStreamBinding) -> None:
        """Only the relay may enable input, after both transports connect."""
        if binding.private is None or binding.owner_control:
            return
        if not binding.input_token or not self.still_live(binding):
            raise ScopeDeniedError("private stream not live")
        with self._lock:
            self._private_inputs[binding.input_token] = binding

    def disable_input(self, binding: AgentStreamBinding) -> None:
        if binding.input_token:
            with self._lock:
                self._private_inputs.pop(binding.input_token, None)

    def private_input(self, token: str, event: object) -> dict[str, str]:
        if not isinstance(token, str) or not _TICKET.fullmatch(token):
            raise ScopeDeniedError("invalid private input capability")
        with self._lock:
            binding = self._private_inputs.get(token)
        if binding is None or binding.private is None or binding.viewer is None:
            raise ScopeDeniedError("private input view unavailable")
        if not self.still_live(binding):
            self.disable_input(binding)
            raise ScopeDeniedError("private input view no longer live")
        # The supervisor independently validates the active lease, viewer,
        # origin and event and serializes input with closure. No replay.
        return self.apps.private_operator_browser_input(
            binding.agent_id,
            binding.session_id,
            binding.viewer,
            event,
            **binding.private.kwargs(),
        )

    def release(self, binding: AgentStreamBinding) -> None:
        """Trusted relay acknowledges actual closure, not a client message."""
        self.disable_input(binding)
        if binding.viewer is not None:
            if binding.private is None:
                self.apps.close_agent_stream(binding.session_id, binding.viewer)
            else:
                self.apps.close_private_agent_stream(
                    binding.session_id, binding.private.handoff, binding.viewer
                )

    def still_live(self, binding: AgentStreamBinding) -> bool:
        try:
            if binding.viewer is None:
                return False
            if binding.owner_control:
                if binding.private is None:
                    return False
                socket = self.apps.private_native_stream_socket(
                    binding.agent_id, binding.session_id, binding.viewer, **binding.private.kwargs()
                )
                if socket != binding.socket or socket.is_symlink():
                    return False
                info = socket.lstat()
                return (
                    stat.S_ISSOCK(info.st_mode)
                    and info.st_uid == self._uid()
                    and (info.st_dev, info.st_ino, info.st_ctime_ns)
                    == (binding.device, binding.inode, binding.created_ns)
                )
            if binding.private is None:
                live = self.apps.agent_stream_live(binding.session_id, binding.viewer)
            else:
                live = self.apps.private_agent_stream_live(
                    binding.agent_id, binding.session_id, binding.viewer, **binding.private.kwargs()
                )
            if not live:
                return False
            now = self._binding(binding.agent_id, binding.session_id, binding.private)
            return (now.device, now.inode, now.created_ns) == (
                binding.device,
                binding.inode,
                binding.created_ns,
            )
        except (
            OSError,
            ValueError,
            RuntimeError,
            CapabilityUnavailableError,
            ScopeDeniedError,
            StateMismatchError,
        ):
            return False
