"""Owner-confirmed live sign-in preparation; no account credential authority."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from potbot.controller.browser_cogs import BrowserControlService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_https_routes import AuthenticatedHTTPSPolicy
from potbot.tools.home_browser_bridge import public_url


class LivePrivateSignInPreparation:
    """Only trusted operator setup creates a fresh exact-host agent browser.

    This creates a pending sign-in approval, not authenticated authority.
    No password, cookie, agent token or raw browser state leaves this class.
    """

    def __init__(
        self, apps, *, gateway_factory: Callable | None = None, enroll_agent: Callable | None = None
    ):
        self.apps = apps
        if gateway_factory is None:
            from potbot.tools.approved_browser_gateway import ApprovedBrowserGateway

            gateway_factory = ApprovedBrowserGateway
        self.gateway_factory = gateway_factory
        self.enroll_agent = enroll_agent
        self._lock = threading.Lock()
        self._used: set[str] = set()

    def prepare(self, command: dict) -> dict:
        keys = {
            "confirm",
            "requestId",
            "agentId",
            "accountId",
            "url",
            "task",
            "postPaths",
            "maxPosts",
            "readAfterSignIn",
        }
        if (
            not isinstance(command, dict)
            or not keys <= set(command) <= keys | {"createAgent", "identityProvider"}
            or command["confirm"] is not True
            or type(command.get("createAgent", False)) is not bool
        ):
            raise ScopeDeniedError("explicit private browser setup required")
        request, account = (UUID(command[k]) for k in ("requestId", "accountId"))
        if str(request) != command["requestId"] or str(account) != command["accountId"]:
            raise ScopeDeniedError("private browser identities invalid")
        create = command.get("createAgent", False)
        if create:
            if command["agentId"] is not None or self.enroll_agent is None:
                raise ScopeDeniedError("fresh agent creation must be explicitly admitted")
            agent = uuid5(self.apps.workspace_id, "private-signin-test:" + request.hex)
        else:
            agent = UUID(command["agentId"])
            if str(agent) != command["agentId"]:
                raise ScopeDeniedError("private browser agent identity invalid")
        url = public_url(command["url"])
        origin = "https://" + str(urlsplit(url).hostname)
        task = command["task"]
        if (
            not isinstance(task, str)
            or not 1 <= len(task) <= 512
            or not task.strip()
            or type(command["postPaths"]) is not list
            or type(command["readAfterSignIn"]) is not bool
        ):
            raise ScopeDeniedError("private browser task scope invalid")
        paths = tuple(command["postPaths"])
        provider = command.get("identityProvider")
        AuthenticatedHTTPSPolicy(
            origin,
            post_paths=paths,
            max_posts=command["maxPosts"],
            expires_unix=time.time() + 300,
            identity_provider=provider,
        )
        if self.apps.agent_displays is None or self.apps.browser_leases is None:
            raise ScopeDeniedError("private agent display not configured")
        # The enrolled home and pinned image must already exist. Never create a
        # new agent identity or transfer another agent's browser here.
        if not create:
            self.apps.agent_displays._agent(agent)
        with self._lock:
            if request.hex in self._used or len(self._used) >= 128:
                raise StateMismatchError(
                    "private browser setup already attempted or capacity reached"
                )
            self._used.add(request.hex)
        gateway = None
        session = None
        phase = "agent-enrollment"
        try:
            if create:
                self.enroll_agent(self.apps, agent, request)
                self.apps.agent_displays._agent(agent)
            phase = "read-only-broker"
            gateway = self.gateway_factory(origin.removeprefix("https://"), request.hex)
            gateway.start()
            phase = "private-browser-launch"
            launched = self.apps.start(
                "controlled-browser",
                agent_id=agent,
                approved_gateway=gateway,
                **({"owner_control": True} if command["maxPosts"] > 0 or provider else {}),
            )
            session = launched["id"]
            if launched.get("state") != "running":
                raise StateMismatchError("private browser did not start")
            phase = "agent-browser-reservation"
            reservation = self.apps.agent_browser_reservation(agent, session, ttl_seconds=300)
            token = reservation["token"]
            phase = "public-read-only-navigation"
            raw = self.apps.prepare_signin_navigation(
                session, url, lease_token=token, actor_agent_id=agent
            )
            # Read-only navigation receipt must remain within the exact host.
            # A challenge or login page is not an authenticated result.
            from potbot.controller.browser_login import exact_origin

            if (
                not isinstance(raw, dict)
                or raw.get("navigationCommitted") is not True
                or type(raw.get("status")) is not int
                or not 200 <= raw["status"] <= 599
                or 300 <= raw["status"] <= 399
                or exact_origin(raw.get("url"), document=True) != origin
            ):
                raise StateMismatchError("private browser navigation origin changed")
            with self.apps.browser_leases.operation(
                session, token, owner_kind="agent", owner_id=agent
            ) as lease:
                self.apps.browser_leases.require_inflight(lease)
            phase = "private-signin-request"
            control = BrowserControlService(
                actor=WorkspaceContext(self.apps.workspace_id, self.apps.principal_id),
                apps=self.apps,
                artifacts=None,
                policy=None,
                approved_sessions=(session,),
                reservations=(lease,),
                private_login_only=True,
            )
            result = control.request_operator_sign_in(
                session,
                origin=origin,
                account=account,
                task_sha256=hashlib.sha256(task.encode("utf-8")).hexdigest(),
                post_paths=paths,
                max_posts=command["maxPosts"],
                read_after=command["readAfterSignIn"],
                identity_provider=provider,
            )
            return result
        except BaseException as error:
            logging.getLogger(__name__).warning(
                "Private sign-in preparation failed: phase=%s exception=%s broker=%s",
                phase,
                type(error).__name__,
                gateway.diagnostics() if callable(getattr(gateway, "diagnostics", None)) else {},
            )
            if session is not None:
                try:
                    self.apps.fence_browser(session)
                except Exception:
                    pass
            if gateway is not None:
                gateway.close()
            raise
