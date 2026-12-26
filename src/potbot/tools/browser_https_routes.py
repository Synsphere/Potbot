"""Sandbox-side, GET/HEAD-only HTTPS fetch through the operator's AF_UNIX CONNECT broker.

Chromium and Playwright still have no AF_INET/AF_INET6 permission. Its ordinary
network requests are aborted or fulfilled from this independently TLS-verified
request; no localhost proxy, firewall change, implicit redirect, or direct
network fallback exists. Browser content is always untrusted.
"""

from __future__ import annotations

import asyncio
import html
import http.client
import ipaddress
import logging
import os
import re
import socket
import ssl
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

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


def _preserve_csp(
    headers: dict[str, str], value: str, *, field_limit: int, total_limit: int
) -> None:
    """Preserve every enforceable policy in the CSP serialized-policy-list.

    CSP3 explicitly allows multiple header fields and requires enforcing
    every policy. The comma-separated serialization retains their
    intersection; never discard or choose the less restrictive policy.
    """
    if (
        not value.isascii()
        or not value.strip()
        or len(value) > field_limit
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise EgressDenied("invalid content security policy header")
    prior = headers.get("content-security-policy")
    combined = value if prior is None else prior + ", " + value
    if len(combined) > total_limit:
        raise EgressDenied("content security policy header budget exceeded")
    headers["content-security-policy"] = combined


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
                    if lower == "content-security-policy":
                        _preserve_csp(headers, value, field_limit=2048, total_limit=8192)
                        continue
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

    async def goto(
        self, page: Any, url: str, *, timeout: float = 8.0, wait_until: str = "domcontentloaded"
    ) -> Any:
        if (
            self._active
            or not 0 < timeout <= 10
            or wait_until not in {"domcontentloaded", "commit"}
        ):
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
                    url, wait_until=wait_until, timeout=max(1, int(remaining * 1000))
                )
                target = self._next
                if target is None:
                    if response is not None and response.headers.get(_REDIRECT_MARKER) is not None:
                        raise EgressDenied("unexpected navigation redirect placeholder")
                    if wait_until == "commit" and (
                        response is None
                        or not 200 <= response.status <= 599
                        or response.status in _REDIRECT_CODES
                        or checked_target(page.url, "GET") != expected
                    ):
                        raise EgressDenied("navigation did not commit an exact scoped document")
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


# Separate, explicit private transport. The public route above never calls it.
_PRIVATE_BODY = 64 * 1024
_PRIVATE_HEADERS = 16 * 1024
_PRIVATE_TYPES = {"application/x-www-form-urlencoded", "application/json"}


# Versioned, opt-in transaction profile; no wildcard DNS or provider API access.
GOOGLE_SIGNIN_PROFILE = "google-v1"
DISTROKID_GOOGLE_SIGNIN_PROFILE = "distrokid-google-v1"
_DISTROKID_ORIGIN = "https://distrokid.com"
_DISTROKID_AUTH_HOST = "auth.distrokid.com"
GOOGLE_PROVIDER_POST_BUDGET = 24
GOOGLE_PROVIDER_HOSTS = (
    "accounts.google.com",
    "www.gstatic.com",
    "ssl.gstatic.com",
    "www.google.com",
    "recaptcha.google.com",
)
_GOOGLE_ACCOUNT_PATHS = (
    "/o/oauth2/",
    "/signin/",
    "/v3/signin/",
    "/v2/signin/",
    "/gsi/",
    "/_/signin/",
    "/_/AccountsSignInUi/",
)
_GOOGLE_ACCOUNT_EXACT = {
    "/ServiceLogin",
    "/AccountChooser",
    "/CheckCookie",
    "/InteractiveLogin",
    "/signin",
}
_GOOGLE_STATIC = {"www.gstatic.com", "ssl.gstatic.com"}
_GOOGLE_CHALLENGE = {"www.google.com", "recaptcha.google.com"}


def identity_provider_hosts(profile: str, primary_host: str) -> tuple[str, ...]:
    if profile == GOOGLE_SIGNIN_PROFILE:
        return GOOGLE_PROVIDER_HOSTS
    if profile == DISTROKID_GOOGLE_SIGNIN_PROFILE and primary_host == "distrokid.com":
        return (*GOOGLE_PROVIDER_HOSTS, _DISTROKID_AUTH_HOST)
    raise EgressDenied("unrecognized identity provider scope")


def _distrokid_oauth_route(url: str, method: str) -> bool:
    """Permit only GET navigation for the explicitly approved Google OAuth intermediary."""
    if method not in {"GET", "HEAD"}:
        return False
    target = urlsplit(url)
    if target.hostname != _DISTROKID_AUTH_HOST:
        return False
    if target.path == "/oauth2/idpresponse":
        return True
    if target.path != "/oauth2/authorize":
        return False
    try:
        query = parse_qs(target.query, keep_blank_values=True, max_num_fields=32)
        callbacks = query.get("redirect_uri", [])
        if query.get("identity_provider") != ["Google"] or len(callbacks) != 1:
            return False
        host, _ = checked_target(callbacks[0], "GET")
        callback = urlsplit(callbacks[0])
        return (
            host == "distrokid.com"
            and callback.netloc == host
            and not callback.fragment
            and callback.path.startswith("/signin/")
            and "%" not in callback.path
            and "\\" not in callback.path
            and not any(part in {".", ".."} for part in callback.path.split("/"))
        )
    except (EgressDenied, ValueError):
        return False


def _google_route(host: str, path: str, method: str) -> str | None:
    # Never accept encoded or dot-segment path aliases in provider scope.
    if "%" in path or "\\" in path or any(p in {".", ".."} for p in path.split("/")):
        return None
    if host == "accounts.google.com":
        if path in _GOOGLE_ACCOUNT_EXACT or path.startswith(_GOOGLE_ACCOUNT_PATHS):
            return "identity"
    elif host in _GOOGLE_STATIC:
        if method in {"GET", "HEAD"} and path.startswith(
            ("/accounts/", "/_/mss/", "/recaptcha/", "/gsi/")
        ):
            return "static"
    elif host in _GOOGLE_CHALLENGE and path.startswith("/recaptcha/"):
        if method in {"GET", "HEAD"} or path.startswith(
            ("/recaptcha/api2/", "/recaptcha/enterprise/")
        ):
            return "challenge"
    return None


class AuthenticatedHTTPSPolicy:
    """Bounded host-issued private session authority; not a public host approval.

    The installed caller must construct this only after an independent
    operator decision for the same browser/account/task. The policy is local
    to that browser context and cannot outlive its upstream CONNECT grant.
    """

    def __init__(
        self,
        origin: str,
        *,
        post_paths: tuple[str, ...],
        expires_unix: float,
        max_posts: int,
        clock: Callable[[], float] = time.time,
        identity_provider: str | None = None,
    ) -> None:
        host, target = checked_target(origin, "GET")
        if (
            origin != "https://" + host
            or target != "/"
            or identity_provider
            not in (None, GOOGLE_SIGNIN_PROFILE, DISTROKID_GOOGLE_SIGNIN_PROFILE)
            or (
                identity_provider == DISTROKID_GOOGLE_SIGNIN_PROFILE and origin != _DISTROKID_ORIGIN
            )
            or (identity_provider is not None and host in GOOGLE_PROVIDER_HOSTS)
            or type(post_paths) is not tuple
            or len(post_paths) > 16
            or len(set(post_paths)) != len(post_paths)
            or type(max_posts) is not int
            or not 0 <= max_posts <= 16
            or bool(post_paths) != bool(max_posts)
            or type(expires_unix) not in (int, float)
            or not clock() < expires_unix <= clock() + 600
        ):
            raise EgressDenied("invalid private HTTPS authority")
        for path in post_paths:
            if (
                not isinstance(path, str)
                or not path.startswith("/")
                or path.startswith("//")
                or "?" in path
                or "#" in path
                or "\\" in path
                or checked_target(origin + path, "GET")[1] != path
                or any(part in {".", ".."} for part in path.split("/"))
                or "%" in path
            ):
                raise EgressDenied("invalid private HTTPS POST path")
        self.origin, self.host, self.post_paths = origin, host, frozenset(post_paths)
        self.expires_unix, self._clock = expires_unix, clock
        self.identity_provider = identity_provider
        self._provider_hosts = (
            identity_provider_hosts(identity_provider, host) if identity_provider else ()
        )
        self._provider_posts = GOOGLE_PROVIDER_POST_BUDGET if identity_provider else 0
        self._posts, self._redirects = max_posts, 16 if identity_provider else 8
        self._lock = threading.Lock()
        self._revoked = False
        self._post_sealed = False

    def seal_posts(self) -> None:
        """Irreversibly close form submissions while retaining scoped reads."""
        with self._lock:
            self._posts = self._provider_posts = 0
            self._post_sealed = True

    def revoke(self) -> None:
        with self._lock:
            self._revoked = True

    def target(self, url: str, method: str) -> tuple[str, str]:
        host, path = checked_target(url, "GET")
        provider = host != self.host
        if (
            method not in {"GET", "HEAD", "POST"}
            or (
                provider
                and (
                    host not in self._provider_hosts
                    or (
                        _google_route(host, urlsplit(url).path, method) is None
                        and not (
                            self.identity_provider == DISTROKID_GOOGLE_SIGNIN_PROFILE
                            and _distrokid_oauth_route(url, method)
                        )
                    )
                )
            )
            or (not provider and method == "POST" and urlsplit(url).path not in self.post_paths)
        ):
            raise EgressDenied("private HTTPS request outside approved scope")
        with self._lock:
            if (
                self._revoked
                or self._clock() >= self.expires_unix
                or ((method == "POST" or provider) and self._post_sealed)
            ):
                raise EgressDenied("private HTTPS authority expired, sealed or revoked")
        return host, path

    def consume_post(self, url: str | None = None) -> None:
        provider = False
        if url is not None:
            host, _ = self.target(url, "POST")
            provider = host != self.host
        with self._lock:
            available = self._provider_posts if provider else self._posts
            if (
                self._revoked
                or self._post_sealed
                or self._clock() >= self.expires_unix
                or available <= 0
            ):
                raise EgressDenied("private HTTPS form budget unavailable")
            # Separate budgets; no automatic replay, including on TLS uncertainty.
            if provider:
                self._provider_posts -= 1
            else:
                self._posts -= 1

    def origin_for(self, url: str) -> str:
        host, _ = checked_target(url, "GET")
        if host == self.host:
            return self.origin
        if host in self._provider_hosts:
            with self._lock:
                if (
                    not self._revoked
                    and not self._post_sealed
                    and self._clock() < self.expires_unix
                ):
                    return "https://" + host
        raise EgressDenied("private HTTPS origin outside approved transaction")

    def allows_frame(self, url: str, frame: Any, *, navigation: bool) -> bool:
        # The original context check is performed by the route handler.
        if (
            self.identity_provider == DISTROKID_GOOGLE_SIGNIN_PROFILE
            and urlsplit(url).hostname == _DISTROKID_AUTH_HOST
        ):
            return navigation and frame is frame.page.main_frame
        if frame is frame.page.main_frame:
            return (
                not navigation
                or self.identity_provider is None
                or urlsplit(url).hostname not in _GOOGLE_STATIC
            )
        if self.identity_provider is None:
            return False
        host = urlsplit(url).hostname or ""
        kind = _google_route(host, urlsplit(url).path, "GET")
        # Only declared GIS or CAPTCHA frames and their admitted resources.
        if navigation and not (
            kind == "challenge"
            or (host == "accounts.google.com" and urlsplit(url).path.startswith("/gsi/"))
        ):
            return False
        if not navigation:
            frame_host = urlsplit(frame.url).hostname or ""
            frame_kind = _google_route(frame_host, urlsplit(frame.url).path, "GET")
            if frame_kind not in {"challenge", "identity"} or kind is None:
                return False
        try:
            return self.origin_for(frame.page.main_frame.url) in {
                self.origin,
                "https://accounts.google.com",
            }
        except EgressDenied:
            return False

    def cookie_domain_allowed(self, host: str, domain: str) -> bool:
        return domain == host or (
            self.identity_provider is not None
            and host
            in {
                "accounts.google.com",
                "www.google.com",
                "recaptcha.google.com",
                "search.google.com",
            }
            and domain == "google.com"
        )

    def redirect(self, url: str, location: str) -> str:
        target = urljoin(url, location)
        self.target(target, "GET")
        with self._lock:
            if self._revoked or self._clock() >= self.expires_unix or self._redirects <= 0:
                raise EgressDenied("private HTTPS redirect budget unavailable")
            self._redirects -= 1
        return target


def _private_request_headers(
    policy: AuthenticatedHTTPSPolicy,
    method: str,
    headers: dict[str, str],
    body: bytes,
    *,
    url: str | None = None,
) -> dict[str, str]:
    if (
        type(body) is not bytes
        or len(body) > _PRIVATE_BODY
        or (method != "POST" and body)
        or type(headers) is not dict
    ):
        raise EgressDenied("private HTTPS request body denied")
    destination = policy.origin_for(url or policy.origin)
    result: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise EgressDenied("invalid private HTTPS request header")
        lower = name.lower()
        if lower not in {"cookie", "origin", "referer", "content-type", "accept", "user-agent"}:
            continue
        if (
            lower in result
            or not value.isascii()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise EgressDenied("unsafe private HTTPS request header")
        if lower == "origin" and policy.origin_for(value) != value:
            raise EgressDenied("private HTTPS submission origin denied")
        if lower == "referer":
            # Never pass OAuth state, code or query strings in Referer.
            value = policy.origin_for(value) + "/"
        if (
            lower == "cookie"
            and policy.identity_provider
            and urlsplit(destination).hostname in _GOOGLE_STATIC
        ):
            continue
        result[lower] = value
    if sum(len(k) + len(v) for k, v in result.items()) > _PRIVATE_HEADERS:
        raise EgressDenied("private HTTPS request headers too large")
    allowed_origins = {destination}
    if policy.identity_provider is not None and url is not None:
        if destination == "https://accounts.google.com" and urlsplit(url).path.startswith("/gsi/"):
            allowed_origins.add(policy.origin)
        elif destination == policy.origin and urlsplit(url).path in policy.post_paths:
            allowed_origins.add("https://accounts.google.com")
    if method == "POST" and (
        result.get("origin") not in allowed_origins
        or result.get("content-type", "").split(";", 1)[0].strip().lower() not in _PRIVATE_TYPES
    ):
        raise EgressDenied("private HTTPS POST must be an approved same-origin form")
    return result


def fetch_authenticated_https(
    url: str,
    method: str,
    *,
    policy: AuthenticatedHTTPSPolicy,
    headers: dict[str, str],
    body: bytes,
    socket_path: str,
    token: str,
    create_socket: Callable[[], socket.socket] = lambda: socket.socket(socket.AF_UNIX),
    ssl_context: ssl.SSLContext | None = None,
) -> RoutedResponse:
    """Authenticated private HTTPS via the same scoped CONNECT/TLS boundary.

    No direct network fallback, raw proxy headers, body retry or secret log.
    Cookies are generated/consumed by Chromium's normal cookie machinery.
    """
    host, target = policy.target(url, method)
    selected = _private_request_headers(policy, method, headers, body, url=url)
    if (
        socket_path != "/home/.tmp/.potbot-connect/egress.sock"
        or not isinstance(token, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)
    ):
        raise EgressDenied("operator broker capability unavailable")
    context = ssl_context or ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise EgressDenied("verified HTTPS connection required")
    with create_socket() as channel:
        channel.settimeout(CONNECT_SECONDS)
        channel.connect(socket_path)
        channel.sendall(
            (
                f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
                f"Proxy-Authorization: Bearer {token}\r\nConnection: close\r\n\r\n"
            ).encode("ascii")
        )
        _read_connect_header(channel)
        with context.wrap_socket(channel, server_hostname=host) as secure:
            secure.settimeout(CONNECT_SECONDS)
            policy.target(url, method)
            if method == "POST":
                policy.consume_post(url)
            wire = [
                f"{method} {target} HTTP/1.1",
                f"Host: {host}",
                "Accept-Encoding: identity",
                "Connection: close",
                *(f"{name}: {value}" for name, value in selected.items()),
            ]
            if method == "POST":
                wire.append(f"Content-Length: {len(body)}")
            secure.sendall(("\r\n".join(wire) + "\r\n\r\n").encode("ascii") + body)
            reply = http.client.HTTPResponse(secure)
            try:
                reply.begin()
                if not 100 <= reply.status <= 599 or reply.getheader(
                    "Content-Encoding", "identity"
                ).lower() not in ("identity", ""):
                    raise EgressDenied("private HTTPS response denied")
                content = reply.read(MAX_BODY + 1) if method != "HEAD" else b""
                if len(content) > MAX_BODY:
                    raise EgressDenied("private HTTPS response too large")
                result: dict[str, str] = {}
                cookies: list[str] = []
                for key, value in reply.getheaders():
                    lower = key.lower()
                    if lower not in _HEADER_KEEP and lower != "set-cookie":
                        continue
                    if len(value) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value):
                        raise EgressDenied("private HTTPS response header denied")
                    if lower == "content-security-policy":
                        _preserve_csp(result, value, field_limit=4096, total_limit=_PRIVATE_HEADERS)
                    elif lower == "set-cookie":
                        # Restrict cookie Domain to this exact admitted host.
                        # Explicit parent-domain credentials need a separate
                        # future shared-account scope, never automatic widening.
                        if policy.identity_provider and host in _GOOGLE_STATIC:
                            continue
                        for attr in value.split(";")[1:]:
                            name, _, domain = attr.strip().partition("=")
                            if name.lower() == "domain" and not policy.cookie_domain_allowed(
                                host, domain.lstrip(".").lower()
                            ):
                                raise EgressDenied("private cookie domain outside approved host")
                        cookies.append(value)
                    elif lower in result:
                        raise EgressDenied("ambiguous private HTTPS response header")
                    else:
                        result[lower] = value
                if cookies:
                    # Playwright Chromium splits newline-separated Set-Cookie
                    # header values into individual headers. Each wire value
                    # above has been checked to contain no line separators.
                    result["set-cookie"] = "\n".join(cookies)
                if sum(len(k) + len(v) for k, v in result.items()) > _PRIVATE_HEADERS:
                    raise EgressDenied("private HTTPS response headers too large")
                result["cache-control"] = "no-store"
                policy.target(url, method)
                return RoutedResponse(reply.status, result, content)
            finally:
                reply.close()


async def install_authenticated_https_routes(
    context: Any,
    socket_path: str,
    token: str,
    *,
    policy: AuthenticatedHTTPSPolicy,
    fetch: Callable[..., RoutedResponse] = fetch_authenticated_https,
    bound_page: Any = None,
) -> None:
    """Install only in an independently authorized private browser context.

    Public install_https_routes is unchanged. This private handler never
    continues a direct browser request. Only admitted navigation redirects
    are supported (same-origin by default, provider scope when explicitly approved): a fresh 200 document applies cookies, then initiates a
    new GET via an inert meta refresh, rather than forwarding a 3xx which
    could bypass Playwright interception. 307/308 are always refused.
    """
    semaphore = asyncio.Semaphore(1)
    bootstrap_remaining = 8

    async def intercept(route: Any) -> None:
        nonlocal bootstrap_remaining
        req = route.request
        phase = "scope"
        try:
            policy.target(req.url, req.method)
            # The approved sandbox owns one browser context. Its top-level
            # windows and popups share that context's cookie store and the
            # single transaction budget. No other context, child frame or
            # worker gains authority. Retain the optional single-page fence
            # for callers that deliberately need it.
            phase = "frame"
            try:
                frame = req.frame
            except Exception:
                # Chromium may issue the popup's first navigation before
                # Playwright exposes its frame. Never forward a frame-less
                # request, even a cookie-bearing GET. An inert local document
                # makes the frame observable before a new GET is considered.
                # No response cookie, remote bytes, POST or body is replayed.
                if (
                    bound_page is not None
                    or req.method != "GET"
                    or not req.is_navigation_request()
                    or req.resource_type != "document"
                    or bootstrap_remaining <= 0
                ):
                    raise EgressDenied("private popup frame not yet admitted") from None
                bootstrap_remaining -= 1
                policy.target(req.url, "GET")
                safe = html.escape(req.url, quote=True)
                await route.fulfill(
                    status=200,
                    headers={
                        "content-type": "text/html; charset=utf-8",
                        "cache-control": "no-store",
                        "content-security-policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                    },
                    body=f'<!doctype html><meta http-equiv="refresh" content="0;url={safe}">',
                )
                return
            page = frame.page
            if (
                page.context is not context
                or (bound_page is not None and page is not bound_page)
                or not policy.allows_frame(req.url, frame, navigation=req.is_navigation_request())
            ):
                raise EgressDenied("private HTTPS requires top-level document scope")
            phase = "request"
            headers = await req.all_headers()
            body = req.post_data_buffer or b""
            phase = "fetch"
            async with semaphore:
                data = await asyncio.wait_for(
                    asyncio.to_thread(
                        fetch,
                        req.url,
                        req.method,
                        policy=policy,
                        headers=headers,
                        body=body,
                        socket_path=socket_path,
                        token=token,
                    ),
                    timeout=10,
                )
            policy.target(req.url, req.method)
            if (
                not isinstance(data, RoutedResponse)
                or not 100 <= data.status <= 599
                or len(data.body) > MAX_BODY
            ):
                raise EgressDenied("invalid private HTTPS response")
            phase = "redirect" if data.status in _REDIRECT_CODES else "deliver"
            if data.status in _REDIRECT_CODES:
                if (
                    data.status not in {301, 302, 303}
                    or not req.is_navigation_request()
                    or not isinstance(data.headers.get("location"), str)
                ):
                    raise EgressDenied("private HTTPS redirect denied")
                target = policy.redirect(req.url, data.headers["location"])
                safe = html.escape(target, quote=True)
                # No script or untrusted response body; apply cookies before
                # the new browser-mediated GET. Never resend a POST body.
                result_headers = {
                    "content-type": "text/html; charset=utf-8",
                    "cache-control": "no-store",
                    "content-security-policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                }
                if "set-cookie" in data.headers:
                    result_headers["set-cookie"] = data.headers["set-cookie"]
                await route.fulfill(
                    status=200,
                    headers=result_headers,
                    body=f'<!doctype html><meta http-equiv="refresh" content="0;url={safe}">',
                )
            else:
                await route.fulfill(status=data.status, headers=data.headers, body=data.body)
        except (Exception, asyncio.CancelledError) as error:
            # Never log the request or arbitrary exception text. Only fixed
            # broker-owned failure categories for top-level navigations.
            categories = {
                "ambiguous private HTTPS response header": "duplicate_header",
                "invalid content security policy header": "invalid_csp",
                "content security policy header budget exceeded": "csp_budget",
                "private HTTPS response header denied": "response_header",
                "private HTTPS response headers too large": "header_budget",
                "private cookie domain outside approved host": "cookie_domain",
                "private HTTPS request outside approved scope": "scope",
                "private HTTPS authority expired, sealed or revoked": "expired",
                "CONNECT gateway denied destination": "connect_denied",
                "browser egress method or URL denied": "url_bound",
                "private HTTPS redirect denied": "redirect_denied",
            }
            if req.is_navigation_request() and req.resource_type == "document":
                reason = (
                    categories.get(str(error), "policy_denial")
                    if isinstance(error, EgressDenied)
                    else "timeout"
                    if isinstance(error, (TimeoutError, asyncio.CancelledError))
                    else "transport_or_browser"
                )
                logging.getLogger(__name__).warning(
                    "Private HTTPS navigation denied: phase=%s reason=%s", phase, reason
                )
            await route.abort("blockedbyclient")

    await context.route("**/*", intercept)
