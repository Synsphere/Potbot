"""Trusted browser-control service bound to one operator Xpra workspace.

No browser is launched here. No CDP host port is exposed. All browser control
passes through the private, bounded Xpra browser RPC of a previously admitted
session. This is a *controller-owned control-plane* service, not a general
Python work handler. Only exact SYN Cogs and independently admitted sessions
can invoke it. Raw DOM data and JPEGs are stored privately as workspace artifacts.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

from potbot.controller.browser_login import Gate, LoginGrant, LoginResolution, LoginResolver
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    IndeterminateExecutionError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.tools.browser_cog_contracts import SESSION_ID, validate_request
from potbot.tools.browser_evidence import BrowserEvidenceRecorder, BrowserEvidenceScope
from potbot.tools.browser_gallery import BrowserEvidenceGallery
from potbot.tools.browser_session_leases import BrowserLease
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.home_browser_bridge import HomeBrowserTransport
from potbot.tools.xpra_app_sessions import XpraApplicationSupervisor


class BrowserControlService:
    """Host-installed browser lease and private evidence boundary.

    Approved session IDs are selected by the operator, never by a model. The
    authorizing ExecutionCogRuntime still calls its independent `admit` hook
    before and after the effect. A new invocation ID is one-use even on error.
    """

    def __init__(
        self,
        *,
        actor: WorkspaceContext,
        apps: XpraApplicationSupervisor | HomeBrowserTransport,
        artifacts: Any,
        policy: ExecutionPolicy | None,
        approved_sessions: tuple[str, ...],
        allow_model_preview: bool = False,
        gallery: BrowserEvidenceGallery | None = None,
        reservations: tuple[BrowserLease, ...] = (),
        login_resolver: LoginResolver | None = None,
        private_login_only: bool = False,
    ) -> None:
        if (
            not isinstance(actor, WorkspaceContext)
            or not isinstance(apps, (XpraApplicationSupervisor, HomeBrowserTransport))
            or apps.workspace_id != actor.workspace_id
            or apps.principal_id != actor.principal_id
        ):
            raise ScopeDeniedError("browser control requires the owning operator workspace")
        if (
            type(private_login_only) is not bool
            or (
                private_login_only
                and (
                    not isinstance(apps, XpraApplicationSupervisor)
                    or artifacts is not None
                    or policy is not None
                    or gallery is not None
                    or allow_model_preview
                    or len(reservations) != 1
                    or len(approved_sessions) != 1
                )
            )
            or (not private_login_only and not isinstance(policy, ExecutionPolicy))
            or not isinstance(approved_sessions, tuple)
            or not 1 <= len(approved_sessions) <= 12
            or len(set(approved_sessions)) != len(approved_sessions)
            or any(
                not isinstance(x, str) or SESSION_ID.fullmatch(x) is None for x in approved_sessions
            )
            or type(allow_model_preview) is not bool
        ):
            raise ScopeDeniedError("browser sessions require a bounded host allowlist")
        self.actor, self.apps, self.policy = actor, apps, policy
        self.approved_sessions = frozenset(approved_sessions)
        self.allow_model_preview = allow_model_preview
        self.recorder = None if private_login_only else BrowserEvidenceRecorder(artifacts, actor)
        self.private_login_only = private_login_only
        if gallery is not None and not isinstance(gallery, BrowserEvidenceGallery):
            raise ScopeDeniedError("browser gallery is not an operator index")
        if (
            not isinstance(reservations, tuple)
            or len(reservations) > 12
            or any(
                not isinstance(v, BrowserLease)
                or v.workspace_id != actor.workspace_id
                or v.owner_kind != "agent"
                or v.session_id not in self.approved_sessions
                for v in reservations
            )
            or len({v.session_id for v in reservations}) != len(reservations)
        ):
            raise ScopeDeniedError("browser reservations must be host-issued for this workspace")
        if isinstance(apps, HomeBrowserTransport) and (
            reservations or approved_sessions != (apps.session,) or allow_model_preview
        ):
            raise ScopeDeniedError(
                "Remote Home browser is limited to its approved private observation"
            )
        if reservations and (
            not isinstance(apps, XpraApplicationSupervisor) or apps.browser_leases is None
        ):
            raise ScopeDeniedError("agent browser reservations require the real Xpra coordinator")
        if login_resolver is not None and (
            not isinstance(login_resolver, LoginResolver) or isinstance(apps, HomeBrowserTransport)
        ):
            raise ScopeDeniedError("Remote Home observation cannot attempt browser login")
        if login_resolver is None and isinstance(apps, XpraApplicationSupervisor):
            # Native store discovery is available by default; the isolated
            # Chromium can offer native passkey UI but has no connected browser-vault provider.
            from potbot.controller.browser_login import (
                ControlledBrowserPasskey,
                NativeKeystoreLogin,
            )
            from potbot.credentials import CredentialStore, credential_profile

            login_resolver = LoginResolver(
                connected=ControlledBrowserPasskey(self._private_login_command),
                native=NativeKeystoreLogin(CredentialStore(credential_profile())),
            )
        self.login_resolver = login_resolver
        self.gallery = gallery
        self.reservations = {v.session_id: v for v in reservations}
        self.artifacts = artifacts
        self._lock = threading.RLock()
        self._wire_lock = threading.RLock()
        self._login_pending: dict[str, tuple[LoginGrant, Callable[[], bool]]] = {}
        self._login_handoffs: dict[str, UUID] = {}
        # The bounded invocation map survives evidence/journal failures. It is
        # also the only source of session identity for post-dispatch fencing.
        self._seen: dict[UUID, str] = {}
        self._fenced: set[str] = set()

    def _authorize(self, actor: WorkspaceContext, session: str, invocation_id: UUID) -> None:
        if (
            self.private_login_only
            or actor != self.actor
            or not isinstance(invocation_id, UUID)
            or (session not in self.approved_sessions)
        ):
            raise ScopeDeniedError("browser session is not approved for this controller scope")
        with self._lock:
            if session in self._login_pending:
                raise ScopeDeniedError("Browser login gate awaits host reconciliation")
            if session in self._fenced:
                raise StateMismatchError(
                    "browser session is fenced; operator reconciliation required"
                )
            if len(self._seen) >= 4096 or invocation_id in self._seen:
                raise StateMismatchError("browser invocation is duplicate or capacity reached")
            self._seen[invocation_id] = session

    def fence(self, session: str) -> None:
        """Operator-only; terminate an uncertain browser, never silently replay."""
        if session not in self.approved_sessions:
            raise ScopeDeniedError("cannot fence a foreign browser")
        # Deny new dispatch BEFORE asking the operator to stop its process.
        # A failed termination RPC must never reopen this service's capability.
        with self._lock:
            self._fenced.add(session)
        self.apps.fence_browser(session)

    def fence_invocation(self, invocation_id: UUID) -> None:
        """Fence an admitted dispatch after a later controller/journal failure.

        The runtime supplies the one-use invocation ID, not a model-selected
        session. Admission failures that never reached this service do nothing.
        This does not claim that the operator confirmed process termination.
        """
        if not isinstance(invocation_id, UUID):
            raise ScopeDeniedError("browser fencing requires a controller invocation UUID")
        with self._lock:
            session = self._seen.get(invocation_id)
        if session is not None:
            self.fence(session)

    @staticmethod
    def _preview(group: str, raw: dict[str, Any]) -> dict[str, Any] | None:
        """Bounded opt-in *model-visible* projection; no raw forms/JPEG/base64."""
        if group == "capture":
            return None
        permitted: tuple[str, ...]
        if group == "observe":
            permitted = (
                "aria",
                "url",
                "title",
                "picker",
                "selected",
                "elements",
                "engine",
                "stealth",
            )
        elif group == "pick":
            permitted = ("picker",)
        else:
            permitted = ("url", "title", "acted", "role", "name", "sent")
        result = {key: raw[key] for key in permitted if key in raw}
        # Explicit size bound rather than truncating arbitrary structured JSON.
        if len(json.dumps(result, ensure_ascii=True).encode("utf-8")) > 8192:
            if "aria" in result and isinstance(result["aria"], str):
                result["aria"] = result["aria"][:3000]
            for name in ("selected", "elements"):
                result.pop(name, None)
        if len(json.dumps(result, ensure_ascii=True).encode("utf-8")) > 8192:
            return None
        return result or None

    def _private_login_command(self, grant: LoginGrant, command: dict[str, str]) -> object:
        if not isinstance(self.apps, XpraApplicationSupervisor) or grant.actor != self.actor:
            raise ScopeDeniedError("private login command has no operator browser")
        reserved = self.reservations.get(grant.session)
        if reserved is not None:
            return self.apps.browser_login_command(
                grant.session,
                command,
                lease_token=reserved.token,
                actor_agent_id=reserved.owner_id,
                private_handoff=self._login_handoffs.get(grant.session),
            )
        return self.apps.browser_login_command(grant.session, command)

    def _current_login_url(self, session: str) -> str:
        reserved = self.reservations.get(session)
        if reserved is not None:
            handoff = self._login_handoffs.get(session)
            if handoff is None or not isinstance(self.apps, XpraApplicationSupervisor):
                raise ScopeDeniedError("agent login requires its private handoff reservation")
            raw = self.apps.browser_login_command(
                session,
                {"op": "state"},
                lease_token=reserved.token,
                actor_agent_id=reserved.owner_id,
                private_handoff=handoff,
            )
        else:
            raw = self.apps.browser_command(session, {"op": "state"})
        if not isinstance(raw, dict) or not isinstance(raw.get("url"), str):
            raise ScopeDeniedError("Browser login origin unavailable")
        return raw["url"]

    def request_operator_sign_in(
        self,
        session: str,
        *,
        origin: str,
        account: UUID,
        task_sha256: str,
        post_paths: tuple[str, ...],
        max_posts: int,
        read_after: bool,
        identity_provider: str | None = None,
    ) -> dict:
        """Trusted host workflow proposal; it cannot grant credentials access."""
        if not isinstance(self.apps, XpraApplicationSupervisor) or session not in self.reservations:
            raise ScopeDeniedError("private sign-in needs a reserved original agent")
        reserved = self.reservations[session]

        def activate(login, approval, still_approved):
            self.resolve_login_gate(
                "login",
                login,
                actor=self.actor,
                task_sha256=task_sha256,
                still_granted=still_approved,
                transport_approval=approval,
            )

        def open_window(authority):
            handoff = self._login_handoffs.get(session)
            if handoff is None:
                raise StateMismatchError("private handoff unavailable")
            return authority.issue_private(
                reserved.owner_id,
                session,
                handoff=handoff,
                principal_id=self.actor.principal_id,
                lease_token=reserved.token,
            )

        return self.apps.private_signin_approvals.request(
            actor=self.actor,
            agent=reserved.owner_id,
            session=session,
            origin=origin,
            account=account,
            task_sha=task_sha256,
            post_paths=post_paths,
            max_posts=max_posts,
            read_after=read_after,
            identity_provider=identity_provider,
            activate=activate,
            cancel=lambda: self.fence(session),
            open_window=open_window,
            on_pending=lambda request_id: self.apps.browser_leases.mark_pending_signin_request(
                session, reserved.token, agent_id=reserved.owner_id, request_id=request_id
            ),
        )

    def resolve_login_gate(
        self,
        gate: Gate,
        grant: LoginGrant,
        *,
        actor: WorkspaceContext,
        task_sha256: str,
        still_granted: Callable[[], bool],
        transport_approval: object | None = None,
    ) -> LoginResolution:
        """Trusted host entrypoint only, not a registered/LLM-callable Cog.

        The explicit login grant authorizes only the connected session and the
        specified account/origin. Permission and other gates never touch secrets.
        During login, ordinary browser Cog dispatch is withheld so it cannot
        capture password-manager UI, issue guesses or replay a pending action.
        """
        if (
            actor != self.actor
            or grant.actor != actor
            or grant.session not in self.approved_sessions
        ):
            raise ScopeDeniedError("Browser login grant is outside current operator scope")
        if gate != "login":
            return LoginResolution("not_login")
        if not isinstance(self.apps, XpraApplicationSupervisor):
            return LoginResolution("unavailable")
        with self._wire_lock:
            with self._lock:
                if grant.session in self._fenced or grant.session in self._login_pending:
                    raise StateMismatchError("Browser login session is fenced or pending")
                self._login_pending[grant.session] = (grant, still_granted)
            # Pause the actual supervisor reservation before reading state or
            # initiating a passkey. Other controller instances cannot bypass it.
            reserved = self.reservations.get(grant.session)
            if reserved is not None:
                self._login_handoffs[grant.session] = self.apps.begin_browser_private_sign_in(
                    grant.session,
                    lease_token=reserved.token,
                    agent_id=reserved.owner_id,
                    grant=grant,
                    still_granted=still_granted,
                    request_id=getattr(transport_approval, "approval_id", None),
                )
            if transport_approval is not None:
                if reserved is None:
                    raise ScopeDeniedError(
                        "authenticated transport requires private agent reservation"
                    )
                self.apps.activate_browser_authenticated_transport(
                    grant.session,
                    agent_id=reserved.owner_id,
                    lease_token=reserved.token,
                    handoff=self._login_handoffs[grant.session],
                    principal_id=actor.principal_id,
                    approval=transport_approval,
                    still_approved=still_granted,
                )
            # Keep ordinary dispatch blocked on any exception or nonverified
            # result. A host must reconcile or replace this session.
            if self.login_resolver is None:
                return LoginResolution("unavailable")
            outcome = self.login_resolver.resolve(
                gate,
                grant,
                actor=actor,
                session=grant.session,
                task_sha256=task_sha256,
                current_url=lambda: self._current_login_url(grant.session),
                still_granted=still_granted,
            )
            if outcome.status == "verified":
                if reserved is not None:
                    # The private input channel must be demonstrably closed and
                    # account verification independently reconciled by the host.
                    return LoginResolution(
                        "verification_required", outcome.checks, outcome.attempted_source
                    )
                with self._lock:
                    self._login_pending.pop(grant.session, None)
            return outcome

    def reconcile_login(
        self,
        grant: LoginGrant,
        *,
        actor: WorkspaceContext,
        independently_verified: Callable[[], bool],
        private_input_closed: Callable[[], bool] | None = None,
    ) -> None:
        """Host-only outcome readback; presence/consent or ambiguous effects do not auto-resume."""
        from potbot.controller.browser_login import exact_origin

        with self._wire_lock, self._lock:
            pending = self._login_pending.get(grant.session)
            if (
                actor != self.actor
                or actor != grant.actor
                or pending is None
                or pending[0] != grant
                or grant.session in self._fenced
            ):
                raise ScopeDeniedError("Browser login outcome remains unresolved")

            handoff = self._login_handoffs.get(grant.session)
            if grant.session in self.reservations:
                if (
                    handoff is None
                    or private_input_closed is None
                    or not isinstance(self.apps, XpraApplicationSupervisor)
                    or self.apps.browser_leases is None
                ):
                    raise ScopeDeniedError("agent login needs trusted private input closure")
                reserved = self.reservations[grant.session]

                def verified_and_sealed() -> bool:
                    if independently_verified() is not True:
                        return False
                    self.apps.finish_browser_authenticated_transport(
                        grant.session,
                        agent_id=reserved.owner_id,
                        lease_token=reserved.token,
                        handoff=handoff,
                        verified=True,
                    )
                    return True

                self.apps.browser_leases.complete_private_sign_in(
                    grant.session,
                    handoff,
                    principal_id=actor.principal_id,
                    current_origin=lambda: self._current_login_url(grant.session),
                    independently_verified=verified_and_sealed,
                    private_input_closed=private_input_closed,
                )
                self._login_handoffs.pop(grant.session)
                self._login_pending.pop(grant.session)
                return

            def current_authority() -> bool:
                return (
                    time.time() < grant.expires_unix
                    and pending[1]() is True
                    and exact_origin(self._current_login_url(grant.session), document=True)
                    == grant.origin
                )

            # Account/task identity, expiry and revocation remain binding
            # throughout independent verification, including user-presence waits.
            try:
                verified = (
                    current_authority() and independently_verified() is True and current_authority()
                )
            except Exception:
                raise ScopeDeniedError("Browser login outcome remains unresolved") from None
            if not verified:
                raise ScopeDeniedError("Browser login outcome remains unresolved")
            self._login_pending.pop(grant.session)

    def dispatch(
        self, group: str, request: object, invocation_id: UUID, actor: WorkspaceContext
    ) -> dict[str, Any]:
        # Credential UI and recorded/browser-model actions must not interleave.
        with self._wire_lock:
            return self._dispatch(group, request, invocation_id, actor)

    def _dispatch(
        self, group: str, request: object, invocation_id: UUID, actor: WorkspaceContext
    ) -> dict[str, Any]:
        """Execute once, write immutable artifacts, then return digest/UUID refs.

        A failed *side-effecting* call is indeterminate, even if the RPC itself
        succeeded but writing its evidence failed. The operator fences the
        session so nobody can retry a possibly submitted form blindly.
        """
        session, cmd = validate_request(group, request)
        self._authorize(actor, session, invocation_id)
        assert self.recorder is not None and self.policy is not None
        kind = {"observe": "observation", "act": "action", "pick": "action", "capture": "capture"}[
            group
        ]
        try:
            reserved = self.reservations.get(session)
            if reserved is not None:
                raw = self.apps.browser_command(
                    session, cmd, lease_token=reserved.token, actor_agent_id=reserved.owner_id
                )
            else:
                raw = self.apps.browser_command(session, cmd)
            if not isinstance(raw, dict):
                raise StateMismatchError("browser returned an invalid observation")
            receipt = self.recorder.record(
                scope=BrowserEvidenceScope(
                    workspace_id=actor.workspace_id,
                    principal_id=actor.principal_id,
                    session_id=session,
                    invocation_id=invocation_id,
                    policy_sha256=self.policy.fingerprint,
                ),
                command=cmd,
                result=raw,
                kind=kind,
                require_image=group == "capture",
            )
            if self.gallery is not None:
                self.gallery.append(
                    actor,
                    BrowserEvidenceScope(
                        workspace_id=actor.workspace_id,
                        principal_id=actor.principal_id,
                        session_id=session,
                        invocation_id=invocation_id,
                        policy_sha256=self.policy.fingerprint,
                    ),
                    receipt,
                )
        except BaseException as error:
            if group in {"act", "pick"}:
                try:
                    self.fence(session)
                except Exception:
                    pass  # Preserve the original failure: no retry or success claim.
                raise IndeterminateExecutionError(
                    "browser action or evidence outcome is uncertain; reconcile fenced session"
                ) from error
            raise
        receipt["preview"] = self._preview(group, raw) if self.allow_model_preview else None
        return receipt
