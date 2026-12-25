"""Narrow trusted Home-to-Xpra observation transport, not a general browser API.

Only an existing agent-owned reservation can be used. No route launches or
reserves a browser, accepts a URL to navigate to, transmits DOM, credentials
or account data, or permits the model to choose an operation.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from potbot.domain.errors import IndeterminateExecutionError, ScopeDeniedError
from potbot.tools.browser_cog_contracts import SESSION_ID


def public_url(value: object) -> str:
    """Require a host-approved HTTPS display URL, without userinfo or parameters."""
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        raise ScopeDeniedError("public browser target is invalid")
    try:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.netloc != parts.hostname
            or parts.query
            or parts.fragment
            or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", parts.hostname)
            or not re.fullmatch(r"/[a-zA-Z0-9._~/-]*", parts.path)
        ):
            raise ValueError()
        hostname = parts.hostname
        assert hostname is not None
        if (
            hostname.rsplit(".", 1)[-1] in {"local", "internal", "localhost", "test", "invalid"}
            or not hostname.rsplit(".", 1)[-1].isalpha()
        ):
            raise ValueError()
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            pass
        else:
            raise ValueError()
    except ValueError:
        raise ScopeDeniedError("public browser target is invalid") from None
    return value


def public_title(value: object) -> str | None:
    # Only an exact operator-approved literal may ever leave the Xpra owner.
    if value is not None and (
        not isinstance(value, str)
        or not 1 <= len(value) <= 120
        or not value.isprintable()
        or not value.strip()
    ):
        raise ScopeDeniedError("public title pin is invalid")
    return value


def observe_public(
    apps: Any,
    *,
    agent_id: UUID,
    session: str,
    lease: str,
    expected: str,
    expected_title: str | None = None,
) -> dict[str, Any]:
    """Return only a comparison of worker's sanitized display URL to an approved URL."""
    public_url(expected)
    public_title(expected_title)
    if not isinstance(agent_id, UUID) or not SESSION_ID.fullmatch(session):
        raise ScopeDeniedError("invalid browser observation scope")
    if apps.browser_leases is None:
        raise ScopeDeniedError("browser observation requires an exclusive agent reservation")
    raw = apps.browser_command(session, {"op": "state"}, lease_token=lease, actor_agent_id=agent_id)
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("url"), str)
        or type(raw.get("url_exact_public")) is not bool
    ):
        raise IndeterminateExecutionError("browser state is missing")
    # The worker deliberately strips query, fragment and credentials. A match is
    # not a full URL or content authenticity proof, nor an account/login claim.
    match = raw["url"] == expected and raw.get("url_exact_public") is True
    return {
        "display_url_matches": match,
        "verified_title": expected_title
        if match and expected_title is not None and raw.get("title") == expected_title
        else None,
    }


class HomeBrowserTransport:
    """Fixed loopback bridge over the existing service channel + exact agent lease."""

    def __init__(
        self,
        *,
        workspace_id: UUID,
        principal_id: UUID,
        agent_id: UUID,
        session: str,
        lease: str,
        expected: str,
        service_token: str,
        expected_title: str | None = None,
        grant_id: UUID | None = None,
        setup_token: str | None = None,
        request: Callable[..., Any] | None = None,
    ) -> None:
        from potbot.core_runtime import XPRA_PORT

        if (
            not all(isinstance(v, UUID) for v in (workspace_id, principal_id, agent_id))
            or not isinstance(session, str)
            or not SESSION_ID.fullmatch(session)
            or not isinstance(lease, str)
            or not 32 <= len(lease) <= 128
            or not isinstance(service_token, str)
            or len(service_token) < 32
            or any(ord(c) < 33 for c in lease + service_token)
        ):
            raise ScopeDeniedError("private browser bridge configuration is invalid")
        self.workspace_id, self.principal_id = workspace_id, principal_id
        self.agent_id, self.session, self._lease = agent_id, session, lease
        self.expected, self._service_token = public_url(expected), service_token
        self.expected_title = public_title(expected_title)
        self.grant_id = grant_id
        self._setup_token = setup_token
        self._navigation_used = False
        self._request = request or httpx.post
        self._url = f"http://127.0.0.1:{XPRA_PORT}/v1/xpra/home-browser"
        self.fenced = False

    def _call(self, operation: str) -> dict[str, Any]:
        body = {
            "workspace_id": str(self.workspace_id),
            "principal_id": str(self.principal_id),
            "agent_id": str(self.agent_id),
            "session_id": self.session,
            "operation": operation,
            "expected_display_url": self.expected,
            "expected_title": self.expected_title,
            "grant_id": str(self.grant_id) if self.grant_id else None,
        }
        try:
            result = self._request(
                self._url,
                json=body,
                headers={
                    "Authorization": "Bearer " + self._service_token,
                    "X-Potbot-Browser-Lease": self._lease,
                    **(
                        {"X-Potbot-Setup-Token": self._setup_token}
                        if operation == "navigate" and self._setup_token
                        else {}
                    ),
                },
                timeout=18,
                follow_redirects=False,
                trust_env=False,
            )
            if result.status_code != 200 or len(result.content) > 4096:
                raise ValueError()

            def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
                result: dict[str, Any] = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError()
                    result[key] = value
                return result

            value = json.loads(result.content, object_pairs_hook=unique)
            if (
                not isinstance(value, dict)
                or set(value) != {"workspace_id", "result"}
                or value["workspace_id"] != str(self.workspace_id)
                or not isinstance(value["result"], dict)
            ):
                raise ValueError()
            payload = value["result"]
            if operation == "observe" and (
                set(payload) != {"display_url_matches", "verified_title"}
                or (
                    payload["verified_title"] is not None
                    and (
                        not payload["display_url_matches"]
                        or payload["verified_title"] != self.expected_title
                    )
                )
                or type(payload["display_url_matches"]) is not bool
            ):
                raise ValueError()
            if operation == "navigate" and (
                set(payload) != {"navigation_returned", "display_url_matches"}
                or payload["navigation_returned"] is not True
                or type(payload["display_url_matches"]) is not bool
            ):
                raise ValueError()
            if operation == "probe" and payload != {"available": True}:
                raise ValueError()
            if operation == "fence" and payload != {"fenced": True}:
                raise ValueError()
            return payload
        except Exception:
            self.fenced = True
            raise IndeterminateExecutionError(
                "private browser bridge did not confirm outcome"
            ) from None

    def available(self) -> bool:
        if self.fenced:
            return False
        try:
            return self._call("probe") == {"available": True}
        except IndeterminateExecutionError:
            return False

    def browser_command(self, session: str, command: object, **_: Any) -> dict[str, Any]:
        if self.fenced or session != self.session:
            raise ScopeDeniedError("browser command is outside fixed Home grant")
        if command == {"op": "state"}:
            operation = "observe"
        elif (
            command == {"op": "navigate", "url": self.expected}
            and self.grant_id is not None
            and self._setup_token
            and not self._navigation_used
        ):
            operation = "navigate"
            self._navigation_used = True
        else:
            raise ScopeDeniedError("browser command is outside fixed Home grant")
        try:
            return self._call(operation)
        except IndeterminateExecutionError:
            try:
                self.fence_browser(session)
            except Exception:
                pass
            raise

    def fence_browser(self, session: str) -> None:
        if session != self.session:
            raise ScopeDeniedError("cannot fence a foreign browser")
        self.fenced = True
        self._call("fence")
