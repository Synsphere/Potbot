"""Host-only login recovery; ordered passkey and credential-vault discovery.

No model-visible password, credential ID, browser profile database, authenticator
private key or serialized browser vault is accepted here. A host adapter uses
its own native sign-in UI and remains responsible for origin/identity binding.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol, cast
from urllib.parse import urlsplit
from uuid import UUID

from potbot.credentials import CredentialStore
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError

Source = Literal["passkey", "browser_vault", "native_keystore"]
Probe = Literal["available", "absent", "locked", "unsupported"]
Attempt = Literal[
    "verified", "submitted", "user_presence", "rejected", "unavailable", "unknown", "handoff"
]
Gate = Literal["login", "authorization", "consent", "mfa", "captcha", "unknown"]
ORDER: tuple[Source, ...] = ("passkey", "browser_vault", "native_keystore")
_PROBES = {"available", "absent", "locked", "unsupported"}
_ATTEMPTS = {
    "verified",
    "submitted",
    "user_presence",
    "rejected",
    "unavailable",
    "unknown",
    "handoff",
}


def exact_origin(value: str, *, document: bool = False) -> str:
    """Accept only canonical HTTPS origins, not userinfo, wildcard or suffix matches."""
    try:
        if type(value) is not str or not 1 <= len(value) <= 2048 or not value.isascii():
            raise ValueError
        if any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
            raise ValueError
        p = urlsplit(value)
        hostname = p.hostname
        port = p.port
        if (
            p.scheme != "https"
            or not hostname
            or p.username is not None
            or p.password is not None
            or not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", hostname
            )
            or any(len(label) > 63 for label in hostname.split("."))
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError
        canonical = f"https://{hostname}" + (f":{port}" if port not in (None, 443) else "")
        if not document and value != canonical:
            raise ValueError
        return canonical
    except (TypeError, ValueError, AttributeError):
        raise ScopeDeniedError("login requires an exact approved HTTPS origin") from None


@dataclass(frozen=True, slots=True)
class LoginGrant:
    """Issued only by the host after explicit approval of a browser/account/task."""

    grant_id: UUID
    actor: WorkspaceContext
    session: str
    origin: str
    account: UUID
    task_sha256: str
    expires_unix: float
    sources: tuple[Source, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.grant_id, UUID)
            or not isinstance(self.actor, WorkspaceContext)
            or not isinstance(self.account, UUID)
            or type(self.session) is not str
            or re.fullmatch(r"[0-9a-f]{32}", self.session) is None
            or type(self.task_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", self.task_sha256) is None
            or type(self.expires_unix) not in (float, int)
            or not time.time() < self.expires_unix <= time.time() + 600
            or type(self.sources) is not tuple
            or not self.sources
            or any(s not in ORDER for s in self.sources)
            or len(set(self.sources)) != len(self.sources)
        ):
            raise ScopeDeniedError("invalid host login grant")
        exact_origin(self.origin)

    @property
    def vault_slot(self) -> str:
        return login_vault_slot(self.actor, self.origin, self.account)


@dataclass(frozen=True, slots=True)
class AuthenticatedTransportGrant:
    """Explicit owner-approved network permission, distinct from LoginGrant."""

    approval_id: UUID
    login: LoginGrant
    post_paths: tuple[str, ...]
    max_posts: int
    expires_unix: float
    read_after_sign_in: bool
    identity_provider: str | None = None

    def __post_init__(self) -> None:
        from potbot.tools.browser_https_routes import AuthenticatedHTTPSPolicy, EgressDenied

        if (
            not isinstance(self.approval_id, UUID)
            or not isinstance(self.login, LoginGrant)
            or type(self.read_after_sign_in) is not bool
            or type(self.expires_unix) not in (float, int)
            or self.expires_unix > self.login.expires_unix
        ):
            raise ScopeDeniedError("invalid authenticated transport approval")
        try:
            AuthenticatedHTTPSPolicy(
                self.login.origin,
                post_paths=self.post_paths,
                max_posts=self.max_posts,
                expires_unix=self.expires_unix,
                identity_provider=self.identity_provider,
            )
        except (EgressDenied, TypeError, ValueError):
            raise ScopeDeniedError("invalid authenticated transport approval") from None


def login_vault_slot(actor: WorkspaceContext, origin: str, account: UUID) -> str:
    """Opaque, stable registration slot; never a browser credential ID."""
    if not isinstance(actor, WorkspaceContext) or not isinstance(account, UUID):
        raise ScopeDeniedError("invalid browser credential registration scope")
    exact_origin(origin)
    material = "\n".join((str(actor.workspace_id), str(actor.principal_id), origin, account.hex))
    return "browser_login." + hashlib.sha256(material.encode()).hexdigest()


class ConnectedBrowserSignIn(Protocol):
    """Trusted connected browser native UI, never a page/LLM/password DB reader.

    Implementations must bind to this session/origin/account and use actual
    browser/OS credential mediation. Returning unavailable means no dispatch.
    Verified requires independently authenticated account readback.
    """

    def probe(self, source: Source, grant: LoginGrant) -> Probe: ...
    def attempt(self, source: Source, grant: LoginGrant) -> Attempt: ...


class ControlledBrowserPasskey:
    """Actual isolated Chromium login affordance; no stored browser-vault access.

    The command function is installed by the trusted controller under the
    current operator/agent lease. Availability means a unique visible passkey
    sign-in button and browser WebAuthn capability, not a stored passkey.
    """

    def __init__(self, command: Callable[[LoginGrant, dict[str, str]], object]) -> None:
        self.command = command

    def _call(self, grant: LoginGrant, operation: str) -> str:
        receipt = self.command(grant, {"op": operation, "origin": grant.origin})
        if (
            type(receipt) is not dict
            or set(receipt) != {"status"}
            or type(receipt["status"]) is not str
        ):
            raise ScopeDeniedError("invalid private passkey receipt")
        return receipt["status"]

    def probe(self, source: Source, grant: LoginGrant) -> Probe:
        if source != "passkey":
            return "unsupported"
        from potbot.domain.errors import InvalidInputError

        try:
            status = self._call(grant, "auth.passkey.probe")
        except InvalidInputError:
            # A previous rootfs explicitly rejected a read-only unknown op.
            return "unsupported"
        if status not in ("available", "unavailable"):
            raise ScopeDeniedError("invalid passkey probe outcome")
        return "available" if status == "available" else "absent"

    def attempt(self, source: Source, grant: LoginGrant) -> Attempt:
        if source != "passkey":
            return "unavailable"
        status = self._call(grant, "auth.passkey.begin")
        if status not in ("user_presence", "unavailable"):
            raise ScopeDeniedError("invalid passkey start outcome")
        return cast(Attempt, status)


class NativeCredentialManagerBridge:
    """Strict adapter for an already-authorized connected browser UI broker.

    The host installs its native connector's request function. Only metadata
    and a one-use initiation command cross this boundary; a provider that
    returns a credential value, arbitrary fields or another scope is rejected.
    There is deliberately no browser-file/DevTools password extraction fallback.
    """

    def __init__(self, request: Callable[[dict[str, str]], object]) -> None:
        self.request = request

    def _call(self, operation: str, source: Source, grant: LoginGrant) -> str:
        if source not in ("passkey", "browser_vault"):
            raise ScopeDeniedError("connected browser cannot read a foreign keystore")
        scope = {
            "grant": str(grant.grant_id),
            "workspace": str(grant.actor.workspace_id),
            "principal": str(grant.actor.principal_id),
            "session": grant.session,
            "origin": grant.origin,
            "account": str(grant.account),
            "source": source,
            "task_sha256": grant.task_sha256,
        }
        receipt = self.request({"operation": operation, **scope})
        if (
            type(receipt) is not dict
            or set(receipt) != {*scope, "status"}
            or any(receipt[key] != value for key, value in scope.items())
            or type(receipt["status"]) is not str
        ):
            raise ScopeDeniedError("native browser login receipt scope is invalid")
        return receipt["status"]

    def probe(self, source: Source, grant: LoginGrant) -> Probe:
        state = self._call("probe", source, grant)
        if state not in _PROBES:
            raise ScopeDeniedError("native browser credential status is invalid")
        return cast(Probe, state)

    def attempt(self, source: Source, grant: LoginGrant) -> Attempt:
        state = self._call("sign_in", source, grant)
        if state not in _ATTEMPTS:
            raise ScopeDeniedError("native browser sign-in status is invalid")
        return cast(Attempt, state)


class NativeKeystoreLogin:
    """Host-only native credential availability, not a plaintext fill adapter."""

    def __init__(self, store: CredentialStore) -> None:
        self.store = store

    def probe(self, grant: LoginGrant) -> Probe:
        try:
            return "available" if self.store.get(grant.vault_slot) is not None else "absent"
        except CapabilityUnavailableError:
            return "locked"

    def attempt(self, grant: LoginGrant) -> Attempt:
        # Do not read again, expose or route the password through browser Cogs:
        # their input/output may be retained. A native private fill integration
        # must be explicitly supplied before this can actually sign in.
        return "handoff"


@dataclass(frozen=True, slots=True)
class LoginResolution:
    status: Literal[
        "not_login",
        "unavailable",
        "verified",
        "user_presence",
        "verification_required",
        "rejected",
        "handoff",
        "uncertain",
    ]
    checks: tuple[tuple[Source, Probe], ...] = ()
    attempted_source: Source | None = None

    def public(self) -> dict[str, object]:
        # No grant identifiers, origin, account references or secret values.
        return {
            "status": self.status,
            "checks": [{"source": k, "state": v} for k, v in self.checks],
            "attempted_source": self.attempted_source,
        }


class LoginResolver:
    """One-use host authorization recovery. Never fall back after an uncertain effect."""

    def __init__(
        self, *, connected: ConnectedBrowserSignIn | None, native: NativeKeystoreLogin | None
    ) -> None:
        self.connected = connected
        self.native = native
        self._used: set[UUID] = set()
        self._lock = threading.Lock()

    def resolve(
        self,
        gate: Gate,
        grant: LoginGrant,
        *,
        actor: WorkspaceContext,
        session: str,
        task_sha256: str,
        current_url: Callable[[], str],
        still_granted: Callable[[], bool],
    ) -> LoginResolution:
        # Permission, consent, MFA, CAPTCHA and unknown gates are not logins.
        # Do not look at ANY credential source in these cases.
        if gate != "login":
            return LoginResolution("not_login")

        def verify_scope() -> None:
            try:
                valid = (
                    actor == grant.actor
                    and session == grant.session
                    and task_sha256 == grant.task_sha256
                    and time.time() < grant.expires_unix
                    and still_granted() is True
                    and exact_origin(current_url(), document=True) == grant.origin
                )
            except Exception:
                raise ScopeDeniedError("login scope verification unavailable") from None
            if not valid:
                raise ScopeDeniedError("login grant is no longer valid for the connected browser")

        verify_scope()
        with self._lock:
            if grant.grant_id in self._used or len(self._used) >= 4096:
                raise ScopeDeniedError("login grant already consumed or capacity reached")
            self._used.add(grant.grant_id)
        checks: list[tuple[Source, Probe]] = []
        for source in ORDER:
            if source not in grant.sources:
                continue
            verify_scope()
            try:
                if source == "native_keystore":
                    state = self.native.probe(grant) if self.native else "unsupported"
                else:
                    state = self.connected.probe(source, grant) if self.connected else "unsupported"
            except CapabilityUnavailableError:
                state = "locked"
            except Exception:
                # Unknown provider exception is not guaranteed to be safe to retry.
                return LoginResolution("uncertain", tuple(checks))
            if type(state) is not str or state not in _PROBES:
                return LoginResolution("uncertain", tuple(checks))
            checks.append((source, state))
            if state != "available":
                continue
            verify_scope()
            try:
                if source == "native_keystore":
                    assert self.native is not None
                    result = self.native.attempt(grant)
                else:
                    assert self.connected is not None
                    result = self.connected.attempt(source, grant)
            except Exception:
                return LoginResolution("uncertain", tuple(checks), source)
            if type(result) is not str or result not in _ATTEMPTS:
                return LoginResolution("uncertain", tuple(checks), source)
            if result == "unavailable":
                # Only an explicitly undispatched outcome may move to another source.
                continue
            try:
                verify_scope()
            except Exception:
                return LoginResolution("uncertain", tuple(checks), source)
            status: dict[
                str,
                Literal[
                    "verified",
                    "verification_required",
                    "user_presence",
                    "rejected",
                    "uncertain",
                    "handoff",
                ],
            ] = {
                "verified": "verified",
                "submitted": "verification_required",
                "user_presence": "user_presence",
                "rejected": "rejected",
                "unknown": "uncertain",
                "handoff": "handoff",
            }
            return LoginResolution(status[result], tuple(checks), source)
        return LoginResolution("unavailable", tuple(checks))
