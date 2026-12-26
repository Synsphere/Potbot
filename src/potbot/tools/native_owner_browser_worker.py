"""One-shot standalone owner Chromium process supervisor.

This worker has no browser command channel. A privileged, authenticated owner
launcher must supply the bounded envelope once over a private pipe, in a
qualified owner-only namespace. It never reads page contents, cookies, browser
logs or credentials and never attaches Playwright or CDP.
"""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.tools.native_owner_browser import (
    NativeOwnerGrant,
    NativeOwnerProxy,
    native_browser_argv,
    verify_private_namespace,
)

_MAX_ENVELOPE = 4096
_PROFILE_ROOT = Path("/home/.tmp/.potbot-owner-browser")
_AUTHORITY = Path("/home/.tmp/potbot-agent-Xauthority")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_DISPLAY = re.compile(r":([1-9][0-9]{0,4})\Z")


@dataclass(frozen=True, slots=True)
class OwnerLaunch:
    grant: NativeOwnerGrant
    host_identity: tuple[int, int]
    gateway_token: str = field(repr=False)
    url: str


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate native owner envelope field")
        values[key] = value
    return values


def parse_owner_launch(raw: bytes) -> OwnerLaunch:
    """The trusted pipe is admission, not a user/model-supplied task payload."""
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_ENVELOPE or not raw.endswith(b"\n"):
        raise ValueError("invalid native owner envelope")
    value = json.loads(raw, object_pairs_hook=_unique)
    if (
        type(value) is not dict
        or set(value)
        != {
            "mode",
            "ownerOnly",
            "sessionId",
            "primaryHost",
            "hosts",
            "expiresUnix",
            "parentNetDevice",
            "parentNetInode",
            "gatewayToken",
            "url",
        }
        or value["mode"] != "owner-native-connect-v1"
        or value["ownerOnly"] is not True
    ):
        raise ValueError("native owner launch requires distinct owner-only scope")
    if not isinstance(value["sessionId"], str):
        raise ValueError("invalid native owner session")
    session = UUID(value["sessionId"])
    if value["sessionId"] != session.hex or type(value["hosts"]) is not list:
        raise ValueError("invalid native owner session or hosts")
    grant = NativeOwnerGrant(
        session,
        value["primaryHost"],
        tuple(value["hosts"]),
        value["expiresUnix"],
        value["mode"],
    )
    identity = (value["parentNetDevice"], value["parentNetInode"])
    token, url = value["gatewayToken"], value["url"]
    if (
        any(type(x) is not int or x <= 0 for x in identity)
        or not isinstance(token, str)
        or not _TOKEN.fullmatch(token)
        or not isinstance(url, str)
        or len(url) > 512
    ):
        raise ValueError("invalid native owner launch parameters")
    # Validate the ordinary starting relying-party navigation now. No OAuth
    # URLs/state, callback tokens or credentials are permitted in the envelope.
    native_browser_argv(grant, port=1024, profile=_PROFILE_ROOT / session.hex, url=url)
    return OwnerLaunch(grant, identity, token, url)


def _private_tmpfs() -> bool:
    mounts = Path("/proc/self/mountinfo").read_text(encoding="utf8").splitlines()
    relevant: list[tuple[str, str]] = []
    for line in mounts:
        pre, _, post = line.partition(" - ")
        parts, filesystem = pre.split(), post.split()
        if len(parts) <= 5 or not filesystem:
            continue
        mount = parts[4]
        if mount == _PROFILE_ROOT.as_posix() or mount.startswith(_PROFILE_ROOT.as_posix() + "/"):
            return False
        if mount in ("/", "/home", "/home/.tmp"):
            relevant.append((mount, filesystem[0]))
    return bool(relevant) and max(relevant, key=lambda row: len(row[0])) in {
        ("/home", "tmpfs"),
        ("/home/.tmp", "tmpfs"),
    }


def require_owner_runtime(launch: OwnerLaunch) -> str:
    """Independent in-guest checks; never replace privileged launch admission."""
    verify_private_namespace(launch.host_identity)
    if os.geteuid() == 0:
        # Chromium must run its own sandbox as an ordinary non-root user.
        raise ValueError("native Chromium cannot run as root")
    status = {
        line.partition(":")[0]: line.partition(":")[2]
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    }
    if (
        any(
            int(status.get(key, "1").strip(), 16) != 0
            for key in ("CapEff", "CapPrm", "CapBnd", "CapAmb")
        )
        or status.get("NoNewPrivs", "").strip() != "1"
        or status.get("Seccomp", "").strip() != "2"
        or not _private_tmpfs()
    ):
        raise ValueError("native owner confinement is not active")
    for entry in Path("/proc/self/fd").iterdir():
        try:
            if os.readlink(entry).startswith("socket:"):
                raise ValueError("native owner launch inherited a socket")
        except FileNotFoundError:
            continue
    display = os.environ.get("DISPLAY", "")
    matched = _DISPLAY.fullmatch(display)
    if (
        matched is None
        or os.environ.get("XAUTHORITY") != str(_AUTHORITY)
        or _AUTHORITY.is_symlink()
        or not _AUTHORITY.is_file()
        or not os.access(_AUTHORITY, os.R_OK)
    ):
        raise ValueError("native owner display unavailable")
    x_socket = Path("/home/.tmp/.X11-unix") / ("X" + matched.group(1))
    if x_socket.is_symlink() or not x_socket.is_socket():
        raise ValueError("native owner display socket unavailable")
    return display


def fresh_profile(grant: NativeOwnerGrant) -> Path:
    """A fresh process-private tmpfs profile; never reuse/export another session."""
    root = _PROFILE_ROOT
    parent = root.parent
    if parent.resolve(strict=True) != parent or not _private_tmpfs():
        raise ValueError("native owner profile is not on private tmpfs")
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("native owner profile root not private")
    profile = root / grant.session_id.hex
    profile.mkdir(mode=0o700, exist_ok=False)
    (profile / "config").mkdir(mode=0o700)
    (profile / "cache").mkdir(mode=0o700)
    return profile


def run_owner_browser(launch: OwnerLaunch, stop: threading.Event) -> int:
    """Start a normal user browser and expire the tunnel; no control protocol."""
    display = require_owner_runtime(launch)
    profile = fresh_profile(launch.grant)
    env = {
        "DISPLAY": display,
        "XAUTHORITY": str(_AUTHORITY),
        "HOME": str(profile),
        "XDG_CONFIG_HOME": str(profile / "config"),
        "XDG_CACHE_HOME": str(profile / "cache"),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    proxy = NativeOwnerProxy(launch.grant, launch.gateway_token, launch.host_identity)
    process: subprocess.Popen[bytes] | None = None
    try:
        proxy.start()
        argv = native_browser_argv(launch.grant, port=proxy.port, profile=profile, url=launch.url)
        # The browser has only its normal UI. No stdin command interface,
        # debugging socket, bearer in argv/env, or private output plumbing.
        process = subprocess.Popen(
            argv,
            cwd=str(profile),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        if stop.wait(1) or process.poll() is not None:
            return 1
        # This asserts only process startup, not a verified window or login.
        print('{"phase":"native_browser_process_started"}', flush=True)
        while not stop.wait(0.25):
            if process.poll() is not None:
                return int(process.returncode or 0)
            if time.time() >= launch.grant.expires_unix:
                # Do not transition to agent access. The trusted supervisor
                # must separately qualify and authorize any RP-only handoff.
                return 0
        return 0
    finally:
        # Closing the proxy fences tunnels before graceful browser termination.
        proxy.close()
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        # Remaining descendants/profile lifetime belong to the supervisor's
        # dedicated cgroup and tmpfs; no recursive deletion or host process kill.


def main() -> int:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        raw = sys.stdin.buffer.readline(_MAX_ENVELOPE + 1)
        sys.stdin.close()
        launch = parse_owner_launch(raw)
        result = run_owner_browser(launch, stop)
        print('{"phase":"native_browser_process_closed"}', flush=True)
        return result
    except Exception:
        # Do not serialize exception text, URLs, fields, profile paths or
        # private output from a browser given an owner sign-in opportunity.
        print('{"phase":"native_browser_launch_rejected"}', flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
