"""Explicit administrator selection for managed read-only HTTPS browser tests.

Absent by default; this does not authorize credentials, cookies, POST, direct
network access or production qualification. The existing scoped CONNECT and
HTTPS route contracts remain responsible for every actual request.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.syn_release.contracts import document, fields
from potbot.syn_release.mesh_endpoint import root_path
from potbot.tools.browser_https_routes import EgressDenied, checked_target
from potbot.tools.connect_policy import ConnectPolicy
from potbot.tools.temporary import allocate_private_posix_directory

_PROFILE = "potbot.browser-readonly-egress/1"
_SELECTION_ROOT = Path("/etc/potbot/workspaces")


def parse_readonly_selection(raw: bytes, workspace: UUID) -> ConnectPolicy:
    data = fields(document(raw), {"profile", "workspace_id", "hosts"})
    if data["profile"] != _PROFILE or data["workspace_id"] != str(workspace):
        raise ScopeDeniedError("Browser egress selection belongs to another workspace or profile")
    if type(data["hosts"]) is not list:
        raise InvalidInputError("Browser egress requires a list of exact HTTPS hostnames")
    return ConnectPolicy(tuple(data["hosts"]))


def installed_readonly_selection(workspace: UUID) -> ConnectPolicy | None:
    candidate = _SELECTION_ROOT / workspace.hex / "browser-readonly-egress.json"
    if not candidate.exists() and not candidate.is_symlink():
        return None
    info = root_path(candidate)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or info.st_nlink != 1
        or not 0 < info.st_size <= 8192
    ):
        raise ScopeDeniedError("Browser read-only egress selection is not administrator-owned")
    fd = os.open(candidate, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        if os.fstat(source.fileno()) != info:
            raise ScopeDeniedError("Browser egress selection changed during read")
        raw = source.read(8193)
    if len(raw) != info.st_size:
        raise ScopeDeniedError("Browser egress selection changed during read")
    return parse_readonly_selection(raw, workspace)


def managed_browser_egress(workspace: UUID) -> dict[str, Any]:
    selection = installed_readonly_selection(workspace)
    if selection is None:
        return {}
    # Unix socket addresses have a short bound; the service owns a new 0700
    # directory outside the guest rootfs/home for this startup only.
    folder = allocate_private_posix_directory(
        Path("/tmp"), prefix=f"potbot-browser-{workspace.hex[:8]}-"
    )
    info = folder.lstat()
    if (
        folder.resolve(strict=True) != folder
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ScopeDeniedError("Browser egress socket directory is not private")
    return {
        "browserEgress": {"hosts": list(selection.hosts), "socket": str(folder / "connect.sock")}
    }


def require_navigation_egress(command: object, policy: ConnectPolicy | None) -> None:
    """Reject known unavailable remote navigation before the browser mutates."""
    if not isinstance(command, dict) or command.get("op") != "navigate":
        return
    url = command.get("url")
    if not isinstance(url, str):
        return  # the normal closed command validator rejects it
    try:
        scheme = urlsplit(url).scheme
    except ValueError:
        return
    if scheme not in ("http", "https"):
        return  # file/about URL constraints remain in the normal validator
    if policy is None:
        raise ScopeDeniedError("Browser read-only HTTPS egress is not configured")
    try:
        host, _ = checked_target(url, "GET")
    except EgressDenied:
        raise ScopeDeniedError(
            "Browser network navigation is not an admitted HTTPS origin"
        ) from None
    if host not in policy.hosts:
        raise ScopeDeniedError("Browser HTTPS destination is outside the operator allowlist")
