"""Owner-only opaque HTTPS CONNECT transport for a standalone browser.

This is a building block, not an enabled browser mode. The privileged launcher
must create a dedicated owner-only network/mount/process namespace and issue a
new explicit host-level grant; existing path-level sign-in grants cannot be
used for this transport. No TLS termination, HTTP interception, browser
instrumentation, DNS resolution or direct network fallback occurs here.
"""

from __future__ import annotations

import math
import os
import re
import select
import socket
import socketserver
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from potbot.domain.errors import DomainError
from potbot.tools.connect_policy import ConnectPolicy, checked_host

_MAX_HEADER = 4096
_MAX_BYTES = 16 * 1024 * 1024  # each direction; host gateway enforces its own cap
_MAX_TUNNEL_SECONDS = 60
_HANDSHAKE_SECONDS = 8
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}\Z")
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,40}\Z")
_ALLOWED_CLIENT_HEADERS = frozenset({"host", "proxy-connection", "connection", "user-agent"})
_EGRESS_SOCKET = Path("/home/.tmp/.potbot-connect/egress.sock")
_ESTABLISHED = b"HTTP/1.1 200 Connection Established\r\n\r\n"
_FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n"
_BUSY = b"HTTP/1.1 503 Busy\r\nConnection: close\r\n\r\n"
_BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n"


@dataclass(frozen=True, slots=True)
class NativeOwnerGrant:
    """A distinct host-level scope, created only by an authenticated owner gate."""

    session_id: UUID
    primary_host: str
    hosts: tuple[str, ...]
    expires_unix: float
    mode: str = "owner-native-connect-v1"

    def __post_init__(self) -> None:
        if (
            type(self.session_id) is not UUID
            or self.mode != "owner-native-connect-v1"
            or type(self.hosts) is not tuple
            or self.primary_host not in self.hosts
            or type(self.expires_unix) not in (int, float)
            or not math.isfinite(self.expires_unix)
            or not 0 < self.expires_unix - time.time() <= 600
        ):
            raise ValueError("invalid native owner CONNECT grant")
        ConnectPolicy(self.hosts)

    def permits(self, authority: str) -> bool:
        if time.time() >= self.expires_unix or authority.count(":") != 1:
            return False
        host, port = authority.split(":")
        try:
            checked_host(host)
        except (DomainError, ValueError, RuntimeError):
            return False
        return port == "443" and host in self.hosts


def parse_connect(header: bytes, grant: NativeOwnerGrant) -> str:
    """Validate one bounded CONNECT handshake; never interpret tunnel content."""
    if (
        type(header) is not bytes
        or len(header) > _MAX_HEADER
        or not header.endswith(b"\r\n\r\n")
        or header.count(b"\r\n\r\n") != 1
    ):
        raise ValueError("invalid native CONNECT request")
    lines = header[:-4].decode("ascii").split("\r\n")
    if not 2 <= len(lines) <= 12:
        raise ValueError("invalid native CONNECT headers")
    first = lines[0].split(" ")
    if len(first) != 3 or first[0] != "CONNECT" or first[2] != "HTTP/1.1":
        raise ValueError("only HTTPS CONNECT is permitted")
    authority = first[1]
    if not grant.permits(authority):
        raise ValueError("CONNECT authority outside owner grant")
    fields: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        key = name.lower()
        if (
            not sep
            or not _HEADER_NAME.fullmatch(name)
            or key not in _ALLOWED_CLIENT_HEADERS
            or key in fields
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise ValueError("invalid native CONNECT headers")
        fields[key] = value.strip()
    if fields.get("host") != authority:
        raise ValueError("native CONNECT Host mismatch")
    return authority


def _read_head(sock: socket.socket, *, deadline: float) -> tuple[bytes, bytes]:
    data = bytearray()
    while len(data) < _MAX_HEADER:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("CONNECT handshake expired")
        sock.settimeout(remaining)
        chunk = sock.recv(min(1024, _MAX_HEADER - len(data)))
        if not chunk:
            raise ValueError("incomplete CONNECT handshake")
        data.extend(chunk)
        if b"\r\n\r\n" in data:
            head, _, extra = bytes(data).partition(b"\r\n\r\n")
            return head + b"\r\n\r\n", extra
    raise ValueError("CONNECT header exceeds budget")


def _relay(
    client: socket.socket,
    gateway: socket.socket,
    grant: NativeOwnerGrant,
    stop: threading.Event,
    *,
    client_extra: bytes = b"",
    gateway_extra: bytes = b"",
) -> None:
    """Relay encrypted bytes unchanged. Never record or parse them."""
    expiry = min(
        time.monotonic() + _MAX_TUNNEL_SECONDS,
        time.monotonic() + max(0.0, grant.expires_unix - time.time()),
    )
    totals = {client: len(client_extra), gateway: len(gateway_extra)}
    for source, destination, extra in (
        (client, gateway, client_extra),
        (gateway, client, gateway_extra),
    ):
        if stop.is_set() or time.monotonic() >= expiry or totals[source] > _MAX_BYTES:
            return
        if extra:
            destination.settimeout(min(4.0, expiry - time.monotonic()))
            destination.sendall(extra)
    while not stop.is_set() and time.monotonic() < expiry:
        readable, _, _ = select.select(
            [client, gateway], [], [], min(0.25, max(0.0, expiry - time.monotonic()))
        )
        for source in readable:
            if stop.is_set() or time.monotonic() >= expiry:
                return
            source.settimeout(min(4.0, expiry - time.monotonic()))
            chunk = source.recv(16384)
            if not chunk:
                return
            totals[source] += len(chunk)
            if totals[source] > _MAX_BYTES:
                return
            destination = gateway if source is client else client
            destination.settimeout(min(4.0, expiry - time.monotonic()))
            destination.sendall(chunk)


def _handle_client(
    client: socket.socket,
    grant: NativeOwnerGrant,
    token: str,
    connect_gateway: Callable[[], socket.socket],
    stop: threading.Event,
) -> None:
    established = False
    response = _FORBIDDEN
    try:
        if stop.is_set() or not _TOKEN.fullmatch(token):
            return
        deadline = min(
            time.monotonic() + _HANDSHAKE_SECONDS,
            time.monotonic() + max(0.0, grant.expires_unix - time.time()),
        )
        head, extra = _read_head(client, deadline=deadline)
        authority = parse_connect(head, grant)
        if stop.is_set() or not grant.permits(authority):
            return
        response = _BAD_GATEWAY
        with connect_gateway() as upstream:
            if stop.is_set() or not grant.permits(authority):
                return
            upstream.settimeout(max(0.001, deadline - time.monotonic()))
            # Only the private gateway receives the bearer. No client headers,
            # cookies, user-agent or proxy authentication are copied.
            upstream.sendall(
                (
                    f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n"
                    f"Proxy-Authorization: Bearer {token}\r\nConnection: close\r\n\r\n"
                ).encode("ascii")
            )
            reply, gateway_extra = _read_head(upstream, deadline=deadline)
            if reply != _ESTABLISHED or stop.is_set() or not grant.permits(authority):
                return
            client.settimeout(max(0.001, deadline - time.monotonic()))
            client.sendall(_ESTABLISHED)
            established = True
            _relay(client, upstream, grant, stop, client_extra=extra, gateway_extra=gateway_extra)
    except (OSError, UnicodeError, ValueError, RuntimeError, DomainError):
        pass
    finally:
        if not established:
            try:
                client.settimeout(0.5)
                client.sendall(response)
            except OSError:
                pass


def network_namespace_identity() -> tuple[int, int]:
    """Linux kernel namespace identity, not an environment-variable claim."""
    info = Path("/proc/self/ns/net").stat()
    return info.st_dev, info.st_ino


def verify_private_namespace(host_identity: tuple[int, int]) -> None:
    """Fail closed unless this process has a separate, loopback-only netns.

    The supervisor must obtain host_identity before the trusted namespace
    transition; never accept it from a page, model or caller-supplied task.
    """
    if (
        os.name != "posix"
        or not isinstance(host_identity, tuple)
        or len(host_identity) != 2
        or any(type(x) is not int or x <= 0 for x in host_identity)
        or network_namespace_identity() == host_identity
    ):
        raise ValueError("native browser requires an independently isolated network namespace")
    dev = Path("/proc/net/dev").read_text(encoding="ascii")
    if {line.split(":", 1)[0].strip() for line in dev.splitlines() if ":" in line} != {"lo"}:
        raise ValueError("native browser namespace has non-loopback interfaces")
    routes = Path("/proc/net/route").read_text(encoding="ascii").splitlines()[1:]
    if any(line.split() and line.split()[0] != "lo" for line in routes):
        raise ValueError("native browser namespace has an external IPv4 route")
    v6 = Path("/proc/net/ipv6_route")
    if v6.exists() and any(
        line.split() and line.split()[-1] != "lo"
        for line in v6.read_text(encoding="ascii").splitlines()
    ):
        raise ValueError("native browser namespace has an external IPv6 route")


class _ProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 8

    def handle_error(self, request: object, client_address: object) -> None:
        # Never emit raw transport exceptions, request data or peer addresses.
        return


class NativeOwnerProxy:
    """A standard loopback HTTP CONNECT proxy, inside the owner netns only."""

    def __init__(self, grant: NativeOwnerGrant, token: str, host_identity: tuple[int, int]):
        if (
            not isinstance(grant, NativeOwnerGrant)
            or not isinstance(token, str)
            or not _TOKEN.fullmatch(token)
        ):
            raise ValueError("invalid native owner transport")
        verify_private_namespace(host_identity)
        if _EGRESS_SOCKET.is_symlink() or not _EGRESS_SOCKET.is_socket():
            raise ValueError("native owner gateway unavailable")
        self._grant = grant
        self._token = token
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(8)
        self._started = False
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                if not proxy._slots.acquire(blocking=False):
                    try:
                        self.request.settimeout(0.5)
                        self.request.sendall(_BUSY)
                    except OSError:
                        pass
                    return
                try:
                    _handle_client(
                        self.request, proxy._grant, proxy._token, proxy._connect, proxy._stop
                    )
                finally:
                    proxy._slots.release()

        self._server = _ProxyServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _connect(self) -> socket.socket:
        # No AF_INET outbound sockets or DNS; only the pre-approved Unix relay.
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            channel.settimeout(_HANDSHAKE_SECONDS)
            channel.connect(str(_EGRESS_SOCKET))
            return channel
        except OSError:
            channel.close()
            raise

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def start(self) -> None:
        if self._started or self._stop.is_set() or time.time() >= self._grant.expires_unix:
            raise ValueError("native owner proxy not available")
        self._started = True
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._started:
            self._server.shutdown()
            self._thread.join(timeout=3)
        self._server.server_close()


def native_browser_argv(
    grant: NativeOwnerGrant, *, port: int, profile: Path, url: str
) -> tuple[str, ...]:
    """Construct a normal Chromium launch, with no remote-control interface.

    The supervisor must place the fresh owner-only profile in a mount that is
    inaccessible to agents and other browser workers. The signed rootfs pins
    the Chromium executable. No OAuth credentials or state belong in argv.
    """
    target = urlsplit(url)
    expected = Path("/home/.tmp/.potbot-owner-browser") / grant.session_id.hex
    if (
        time.time() >= grant.expires_unix
        or type(port) is not int
        or not 1024 <= port <= 65535
        or profile != expected
        or target.scheme != "https"
        or target.netloc != grant.primary_host
        or target.query
        or target.fragment
        or not target.path.startswith("/")
        or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url)
    ):
        raise ValueError("invalid standalone browser launch")
    return (
        "/usr/bin/chromium",
        f"--user-data-dir={profile}",
        f"--proxy-server=http://127.0.0.1:{port}",
        "--proxy-bypass-list=<-loopback>",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    )
