"""Host-only one-use exact-origin approval broker."""

from __future__ import annotations

import secrets
import time
from pathlib import Path

from potbot.tools.browser_approvals import BROWSER_TTL_SECONDS
from potbot.tools.browser_connect_gateway import BrowserConnectGateway, ConnectPolicy
from potbot.tools.temporary import allocate_private_posix_directory


class ApprovedBrowserGateway(BrowserConnectGateway):
    """One disposable private broker for exactly one approved browser session."""

    def __init__(self, host: str, approval_id: str) -> None:
        self.approval_id = approval_id
        self._primary_host = host
        self.directory = allocate_private_posix_directory(
            Path("/tmp"), prefix="potbot-approved-browser-"
        )
        super().__init__(
            self.directory / "connect.sock",
            policy=ConnectPolicy((host,)),
            token=secrets.token_urlsafe(32),
            deadline=time.monotonic() + BROWSER_TTL_SECONDS,
        )

    def admit_identity_provider(self, profile: str, expires_unix: float) -> None:
        from potbot.tools.browser_https_routes import identity_provider_hosts

        hosts = identity_provider_hosts(profile, self._primary_host)
        if self.expired or self.policy.hosts != (self._primary_host,):
            raise ValueError("identity provider not admitted")
        remaining = expires_unix - time.time()
        if not 0 < remaining <= 600:
            raise ValueError("identity provider expiry")
        self.deadline = min(self.deadline or float("inf"), time.monotonic() + remaining)
        self.policy = ConnectPolicy(tuple(dict.fromkeys((self._primary_host, *hosts))))

    def seal_identity_provider(self) -> None:
        self.policy = ConnectPolicy((self._primary_host,))

    def close(self) -> None:
        self.deadline = time.monotonic()
        self.stop()
        try:
            self.directory.rmdir()  # empty owned directory only, never recursive
        except OSError:
            pass
