"""Sandbox-side, GET/HEAD-only HTTPS fetch through the operator's AF_UNIX CONNECT broker.

Chromium and Playwright still have no AF_INET/AF_INET6 permission. Its ordinary
network requests are aborted or fulfilled from this independently TLS-verified
request; no localhost proxy, firewall change, implicit redirect, or direct
network fallback exists. Browser content is always untrusted.
"""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import os
import re
import socket
import ssl
import stat
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_BODY = 4 * 1024 * 1024
MAX_HEADER = 4096
CONNECT_SECONDS = 6.0
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
_HEADER_KEEP = frozenset(
    {
        "content-type",
        "cache-control",
        "content-security-policy",
        "x-content-type-options",
        "access-control-allow-origin",
        "access-control-allow-credentials",
        "access-control-expose-headers",
        "cross-origin-resource-policy",
        "cross-origin-opener-policy",
        "cross-origin-embedder-policy",
        "location",
    }
)


class EgressDenied(RuntimeError):
    """An unavailable or unauthorized remote request, without secret-bearing details."""


@dataclass(frozen=True, slots=True)
class RoutedResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def checked_target(url: str, method: str) -> tuple[str, str]:
    """Validate URL syntax before giving *any* host bytes to the broker."""
    if (
        not isinstance(url, str)
        or len(url) > 2048
        or not url.isascii()
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
        or method not in {"GET", "HEAD"}
    ):
        raise EgressDenied("browser egress method or URL denied")
    try:
        target = urlsplit(url)
        host = target.hostname or ""
        if (
            target.scheme != "https"
            or target.username is not None
            or target.password is not None
            or target.port not in (None, 443)
            or not _HOST.fullmatch(host)
            or host != host.lower()
            or host.endswith(".")
            or "." not in host
            or any(
                not part
                or part.startswith("-")
                or part.endswith("-")
                or part.startswith("xn--")
                or len(part) > 63
                for part in host.split(".")
            )
            or target.netloc != host
            and target.netloc != host + ":443"
        ):
            raise EgressDenied("browser egress destination denied")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise EgressDenied("literal IP browser destinations are forbidden")
        request_target = urlunsplit(("", "", target.path or "/", target.query, ""))
        if len(request_target.encode("ascii")) > 2048:
            raise EgressDenied("browser egress path too long")
        return host, request_target
    except (UnicodeError, ValueError):
        raise EgressDenied("browser egress URL invalid") from None


def _read_connect_header(sock: socket.socket) -> bytes:
    data = bytearray()
    while b"\r\n\r\n" not in data and len(data) < MAX_HEADER:
        chunk = sock.recv(min(512, MAX_HEADER - len(data)))
        if not chunk:
            raise EgressDenied("CONNECT gateway closed the socket")
        data.extend(chunk)
    header, separator, extra = bytes(data).partition(b"\r\n\r\n")
    if not separator or extra or not header.startswith(b"HTTP/1.1 200 "):
        raise EgressDenied("CONNECT gateway denied destination")
    return header


def fetch_https(
    url: str,
    method: str,
    *,
    socket_path: str,
    token: str,
    create_socket: Callable[[], socket.socket] = lambda: socket.socket(socket.AF_UNIX),
    ssl_context: ssl.SSLContext | None = None,
) -> RoutedResponse:
    """No trust_env, no redirects, no insecure TLS, no web-controlled proxy headers."""
    host, target = checked_target(url, method)
    if (
        not isinstance(socket_path, str)
        or not socket_path.startswith("/home/.tmp/.potbot-connect/")
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)
    ):
        raise EgressDenied("operator broker capability unavailable")
    context = ssl_context or ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise EgressDenied("verified HTTPS connection required")
    with create_socket() as channel:
        channel.settimeout(CONNECT_SECONDS)
        channel.connect(socket_path)
        header = (
            f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
            f"Proxy-Authorization: Bearer {token}\r\nConnection: close\r\n\r\n"
        )
        channel.sendall(header.encode("ascii"))
        _read_connect_header(channel)
        # TLS verification happens inside the sandbox using the image's pinned
        # certificate store. The operator relays ciphertext, not HTTP content.
        with context.wrap_socket(channel, server_hostname=host) as secure:
            secure.settimeout(CONNECT_SECONDS)
            request = (
                f"{method} {target} HTTP/1.1\r\nHost: {host}\r\n"
                "Accept: */*\r\nAccept-Encoding: identity\r\n"
                "User-Agent: PotbotBrowser/1\r\nConnection: close\r\n\r\n"
            )
            secure.sendall(request.encode("ascii"))
            reply = http.client.HTTPResponse(secure)
            reply.begin()
            try:
                if not 100 <= reply.status <= 599 or reply.getheader(
                    "Content-Encoding", "identity"
                ).lower() not in ("identity", ""):
                    raise EgressDenied("remote response encoding denied")
                body = reply.read(MAX_BODY + 1) if method != "HEAD" else b""
                if len(body) > MAX_BODY:
                    raise EgressDenied("remote response size exceeded")
                headers: dict[str, str] = {}
                for key, value in reply.getheaders():
                    lower = key.lower()
                    if (
                        lower in _HEADER_KEEP
                        and lower not in headers
                        and len(value) <= 2048
                        and not any(c in value for c in ("\r", "\n", "\x00"))
                    ):
                        headers[lower] = value
                return RoutedResponse(reply.status, headers, body)
            finally:
                reply.close()


def _read_token_file(path: str) -> str:
    if path != "/home/.tmp/.potbot-connect/token":
        raise EgressDenied("unexpected CONNECT token mount")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
                raise EgressDenied("insecure CONNECT token mount")
            raw = os.read(fd, 129)
        finally:
            os.close(fd)
    except OSError as error:
        raise EgressDenied("CONNECT token mount unavailable") from error
    try:
        token = raw.decode("ascii")
    except UnicodeError as error:
        raise EgressDenied("invalid CONNECT token") from error
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise EgressDenied("invalid CONNECT token")
    return token


def require_egress_config(
    environment: dict[str, str] | None = None,
    *,
    read_token: Callable[[str], str] = _read_token_file,
) -> tuple[str, str] | None:
    """Only the operator's readonly FD-backed capability can enable guest fetches."""
    env = os.environ if environment is None else environment
    sock = env.get("POTBOT_BROWSER_CONNECT_SOCKET")
    token_file = env.get("POTBOT_BROWSER_CONNECT_TOKEN_FILE")
    if sock is None and token_file is None:
        return None
    if (
        not isinstance(sock, str)
        or sock != "/home/.tmp/.potbot-connect/egress.sock"
        or token_file != "/home/.tmp/.potbot-connect/token"
    ):
        raise EgressDenied("partial or invalid browser egress grant")
    token = read_token(token_file)
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise EgressDenied("invalid browser egress token")
    return sock, token


# Playwright route handlers are not invoked again for browser-followed redirects.
# A bounded explicit top-level navigation must therefore consume the redirect
# inside the broker, never ask Chromium to follow it over direct networking.
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_REDIRECT_MARKER = "x-potbot-redirect-placeholder"
_REDIRECT_HEADERS = {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'",
    _REDIRECT_MARKER: "1",
}
_MAX_REDIRECT_HOPS = 4


class RoutedNavigation:
    """One explicit GET navigation, same approved origin and bounded redirects.

    A trusted route handler converts an admitted top-level redirect into a
    private inert placeholder. The command then performs a fresh navigation to
    the validated target through the same HTTPS broker, preserving the actual
    final document URL. The placeholder is never reported as a page success.
    """

    def __init__(self) -> None:
        self._active = False
        self._frame: Any = None
        self._expected: tuple[str, str] | None = None
        self._next: str | None = None

    def capture(self, request: Any, response: RoutedResponse) -> bool:
        if (
            not self._active
            or response.status not in _REDIRECT_CODES
            or request.method != "GET"
            or not request.is_navigation_request()
            or request.frame is not self._frame
            or checked_target(request.url, "GET") != self._expected
            or self._next is not None
        ):
            return False
        location = response.headers.get("location")
        if not isinstance(location, str) or not location or len(location) > 2048:
            raise EgressDenied("missing or invalid navigation redirect")
        target = urljoin(request.url, location)
        origin, _ = checked_target(request.url, "GET")
        next_origin, _ = checked_target(target, "GET")
        if origin != next_origin:
            raise EgressDenied("redirect requires a separately approved origin")
        self._next = target
        return True

    async def goto(self, page: Any, url: str, *, timeout: float = 8.0) -> Any:
        if self._active or not 0 < timeout <= 10:
            raise EgressDenied("navigation is already active or unbounded")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        visited: set[tuple[str, str]] = set()
        self._frame = page.main_frame
        self._active = True
        try:
            for hop in range(_MAX_REDIRECT_HOPS + 1):
                expected = checked_target(url, "GET")
                if expected in visited:
                    raise EgressDenied("navigation redirect loop")
                visited.add(expected)
                self._expected, self._next = expected, None
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("navigation redirect deadline")
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=max(1, int(remaining * 1000))
                )
                target = self._next
                if target is None:
                    if response is not None and response.headers.get(_REDIRECT_MARKER) is not None:
                        raise EgressDenied("unexpected navigation redirect placeholder")
                    return response
                if (
                    response is None
                    or response.status != 200
                    or response.headers.get(_REDIRECT_MARKER) != "1"
                ):
                    raise EgressDenied("navigation redirect was not confirmed")
                if hop == _MAX_REDIRECT_HOPS:
                    raise EgressDenied("navigation redirect hop limit")
                url = target
            raise AssertionError("unreachable")
        finally:
            self._active, self._frame, self._expected, self._next = False, None, None, None


async def install_https_routes(
    context: Any,
    socket_path: str,
    token: str,
    *,
    fetch: Callable[..., RoutedResponse] = fetch_https,
    navigation: RoutedNavigation | None = None,
) -> None:
    """Install before first page; any failure must abort, never route.continue_."""
    semaphore = asyncio.Semaphore(4)

    async def intercept(route: Any) -> None:
        request = route.request
        try:
            checked_target(request.url, request.method)
            async with semaphore:
                data = await asyncio.wait_for(
                    asyncio.to_thread(
                        fetch,
                        request.url,
                        request.method,
                        socket_path=socket_path,
                        token=token,
                    ),
                    timeout=10,
                )
            if (
                not isinstance(data, RoutedResponse)
                or not 100 <= data.status <= 599
                or len(data.body) > MAX_BODY
            ):
                raise EgressDenied("invalid broker response")
            if data.status in _REDIRECT_CODES:
                if navigation is None or not navigation.capture(request, data):
                    raise EgressDenied("unbound HTTPS redirect denied")
                # A 3xx would bypass the route handler on its next hop. Return
                # only this inert, internally marked document to the explicit
                # command, which must confirm it before the next brokered GET.
                await route.fulfill(status=200, headers=_REDIRECT_HEADERS, body=b"")
            else:
                await route.fulfill(status=data.status, headers=data.headers, body=data.body)
        except (Exception, asyncio.CancelledError):
            await route.abort("blockedbyclient")

    await context.route("**/*", intercept)
