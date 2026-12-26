"""Private authenticated HTTPS contract; no real account or external network."""

import datetime
import socket
import ssl
import threading
import time

import pytest

from potbot.tools.browser_https_routes import (
    AuthenticatedHTTPSPolicy,
    EgressDenied,
    checked_target,
    fetch_authenticated_https,
)

ORIGIN = "https://fixture.example"
SOCKET = "/home/.tmp/.potbot-connect/egress.sock"
TOKEN = "t" * 44


def policy():
    return AuthenticatedHTTPSPolicy(
        ORIGIN,
        post_paths=("/login",),
        expires_unix=time.time() + 120,
        max_posts=1,
    )


def test_private_scope_is_separate_bounded_and_does_not_allow_public_post():
    p = policy()
    with pytest.raises(EgressDenied):
        checked_target(ORIGIN + "/login", "POST")
    for url, method in [
        (ORIGIN + "/other", "POST"),
        ("https://other.example/login", "POST"),
        (ORIGIN + "/login", "PUT"),
        (ORIGIN + "/login", "DELETE"),
    ]:
        with pytest.raises(EgressDenied):
            p.target(url, method)
    assert p.target(ORIGIN + "/login", "POST") == ("fixture.example", "/login")
    p.consume_post()
    with pytest.raises(EgressDenied):
        p.consume_post()
    p.revoke()
    with pytest.raises(EgressDenied):
        p.target(ORIGIN + "/account", "GET")


def test_verified_tls_and_exact_post_origin_required_before_socket_connect():
    p = policy()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with pytest.raises(EgressDenied):
        fetch_authenticated_https(
            ORIGIN + "/login",
            "POST",
            policy=p,
            headers={"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"},
            body=b"a=b",
            socket_path=SOCKET,
            token=TOKEN,
            ssl_context=context,
            create_socket=lambda: pytest.fail("unverified socket opened"),
        )
    with pytest.raises(EgressDenied):
        fetch_authenticated_https(
            ORIGIN + "/login",
            "POST",
            policy=p,
            headers={
                "origin": "https://other.example",
                "content-type": "application/x-www-form-urlencoded",
            },
            body=b"a=b",
            socket_path=SOCKET,
            token=TOKEN,
            create_socket=lambda: pytest.fail("foreign origin"),
        )


def test_real_tls_cookie_bearing_post_and_multiple_set_cookies(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture.example")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(minutes=5))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("fixture.example")]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    client_tls = ssl.create_default_context(cafile=str(cert_path))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    left, right = socket.socketpair()
    errors = []

    def recv_headers(sock):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(1)
            if not chunk:
                raise AssertionError("fixture disconnected")
            data += chunk
        return data

    def server():
        try:
            with right:
                right.settimeout(5)
                assert recv_headers(right).startswith(b"CONNECT fixture.example:443 HTTP/1.1\r\n")
                right.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                with server_tls.wrap_socket(right, server_side=True) as tls:
                    wire = recv_headers(tls)
                    assert wire.startswith(b"POST /login HTTP/1.1\r\n")
                    assert b"cookie: fixture=synthetic" in wire
                    assert b"Content-Length: 3" in wire
                    assert tls.recv(3) == b"a=b"
                    tls.sendall(
                        b"HTTP/1.1 303 See Other\r\nLocation: /account\r\n"
                        b"Content-Security-Policy: script-src 'self'\r\n"
                        b"Content-Security-Policy: script-src 'none'\r\n"
                        b"Set-Cookie: a=1; Secure; HttpOnly; Path=/\r\n"
                        b"Set-Cookie: b=2; Secure; HttpOnly; Path=/\r\nContent-Length: 0\r\n\r\n"
                    )
        except BaseException as exc:
            errors.append(exc)

    class Connected(socket.socket):
        def connect(self, address):
            assert address == SOCKET

    thread = threading.Thread(target=server)
    thread.start()
    try:
        result = fetch_authenticated_https(
            ORIGIN + "/login",
            "POST",
            policy=policy(),
            body=b"a=b",
            headers={
                "origin": ORIGIN,
                "cookie": "fixture=synthetic",
                "content-type": "application/x-www-form-urlencoded",
            },
            socket_path=SOCKET,
            token=TOKEN,
            ssl_context=client_tls,
            create_socket=lambda: Connected(fileno=left.detach()),
        )
        assert result.status == 303
        assert result.headers["set-cookie"].split("\n") == [
            "a=1; Secure; HttpOnly; Path=/",
            "b=2; Secure; HttpOnly; Path=/",
        ]
        assert result.headers["location"] == "/account"
        assert result.headers["content-security-policy"] == "script-src 'self', script-src 'none'"
    finally:
        left.close()
        thread.join(8)
    assert not thread.is_alive() and not errors


def test_csp_preserves_all_policies_and_fail_closed_bounds():
    from potbot.tools.browser_https_routes import _preserve_csp

    headers = {}
    _preserve_csp(headers, "script-src 'self'", field_limit=128, total_limit=128)
    _preserve_csp(headers, "script-src 'none'", field_limit=128, total_limit=128)
    assert headers == {"content-security-policy": "script-src 'self', script-src 'none'"}
    before = headers.copy()
    for invalid in ("", "x" * 129, "default-src *\r\nX-Evil: 1", "x\u0090"):
        with pytest.raises(EgressDenied):
            _preserve_csp(headers, invalid, field_limit=128, total_limit=128)
        assert headers == before
    with pytest.raises(EgressDenied):
        _preserve_csp(headers, "x" * 110, field_limit=128, total_limit=128)
    assert headers == before
