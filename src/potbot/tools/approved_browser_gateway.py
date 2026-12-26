"""Host-only one-use exact-origin approval broker."""

from __future__ import annotations

import secrets
import tempfile
import time
from pathlib import Path

from potbot.tools.browser_approvals import BROWSER_TTL_SECONDS
from potbot.tools.browser_connect_gateway import BrowserConnectGateway, ConnectPolicy


class ApprovedBrowserGateway(BrowserConnectGateway):
    """One disposable private broker for exactly one approved browser session."""

    def __init__(self, host: str, approval_id: str) -> None:
        self.approval_id = approval_id
        self.directory = Path(tempfile.mkdtemp(prefix="potbot-approved-browser-", dir="/tmp"))
        super().__init__(
            self.directory / "connect.sock",
            policy=ConnectPolicy((host,)),
            token=secrets.token_urlsafe(32),
            deadline=time.monotonic() + BROWSER_TTL_SECONDS,
        )

    def close(self) -> None:
        self.deadline = time.monotonic()
        self.stop()
        try:
            self.directory.rmdir()  # empty owned directory only, never recursive
        except OSError:
            pass
