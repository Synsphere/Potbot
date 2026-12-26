"""Opaque native-owner CONNECT transport, synthetic fixtures only."""

from __future__ import annotations

import datetime
import socket
import ssl
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.tools import native_owner_browser as native

HOST = "fixture.example"
AUTHORITY = HOST + ":443"
TOKEN = "a" * 43


def grant(**kwargs):
    return native.NativeOwnerGrant(
        session_id=uuid4(),
        primary_host=HOST,
        hosts=(HOST,),
        expires_unix=time.time() + 90,
        **kwargs,
    )


def request(line=f"CONNECT {AUTHORITY} HTTP/1.1", headers=(f"Host: {AUTHORITY}",)):
    return ("\r\n".join((line, *headers)) + "\r\n\r\n").encode("ascii")


def test_exact_host_and_valid_browser_headers():
    scope = grant()
    assert (
        native.parse_connect(
            request(
                headers=(
                    f"Host: {AUTHORITY}",
                    "Proxy-Connection: keep-alive",
                    "User-Agent: Chromium",
                )
            ),
            scope,
        )
        == AUTHORITY
    )
    assert native.parse_connect(request(), scope) == AUTHORITY


@pytest.mark.parametrize(
    "head",
    [
        request(line="GET https://fixture.example/ HTTP/1.1"),
        request(line="CONNECT other.example:443 HTTP/1.1"),
        request(line="CONNECT fixture.example:80 HTTP/1.1"),
        request(line="CONNECT fixture.example.evil.example:443 HTTP/1.1"),
        request(line="CONNECT 127.0.0.1:443 HTTP/1.1"),
        request(line="CONNECT fixture.example.:443 HTTP/1.1"),
        request(line="CONNECT fixture.example:443 HTTP/1.0"),
        request(headers=("Host: other.example:443",)),
        request(headers=(f"Host: {AUTHORITY}", f"Host: {AUTHORITY}")),
        request(
            headers=(f"Host: {AUTHORITY}", "Proxy-Authorization: Bearer not-the-operator-token")
        ),
        request(headers=(f"Host: {AUTHORITY}", "Cookie: private=value")),
        request(headers=(f"Host: {AUTHORITY}", "Content-Length: 4")),
        request(headers=(f"Host: {AUTHORITY}", "Transfer-Encoding: chunked")),
        request(headers=(f"Host: {AUTHORITY}", "X-Arbitrary: private")),
        request(headers=(f"Host: {AUTHORITY}", "User-Agent: a\tb")),
        request(headers=(f"Host: {AUTHORITY}", "User-Agent: " + "x" * 4096)),
        request() + b"GET / HTTP/1.1\r\n\r\n",
        request()[:-1],
    ],
)
def test_rejected_connect_requests(head):
    with pytest.raises(ValueError):
        native.parse_connect(head, grant())


def test_expired_and_wrong_mode_never_admitted(monkeypatch):
    scope = grant()
    monkeypatch.setattr(native.time, "time", lambda: scope.expires_unix)
    with pytest.raises(ValueError):
        native.parse_connect(request(), scope)
    with pytest.raises(ValueError):
        grant(mode="distrokid-google-v1")


def test_native_chromium_launch_not_instrumented():
    scope = grant()
    profile = Path("/home/.tmp/.potbot-owner-browser") / scope.session_id.hex
    argv = native.native_browser_argv(
        scope, port=32400, profile=profile, url=f"https://{HOST}/signin/"
    )
    assert argv[0] == "/usr/bin/chromium"
    assert "--proxy-server=http://127.0.0.1:32400" in argv
    assert f"--user-data-dir={profile}" in argv
    assert not any(
        text.startswith(
            (
                "--remote-debugging",
                "--ignore-certificate",
                "--disable-web-security",
                "--user-agent",
                "--no-sandbox",
            )
        )
        for text in argv
    )
    for url in (
        "https://other.example/",
        f"https://{HOST}/?state=SECRET",
        f"https://{HOST}@other.example/",
    ):
        with pytest.raises(ValueError):
            native.native_browser_argv(scope, port=32400, profile=profile, url=url)
    with pytest.raises(ValueError):
        native.native_browser_argv(
            scope, port=32400, profile=Path("/home/agent"), url=f"https://{HOST}/"
        )


def test_host_network_namespace_is_rejected():
    try:
        host = native.network_namespace_identity()
    except OSError:
        host = (1, 1)
    with pytest.raises(ValueError, match="isolated network namespace"):
        native.verify_private_namespace(host)


def test_malformed_request_never_calls_gateway():
    client, worker = socket.socketpair()
    accesses = []

    def connect():
        accesses.append(True)
        raise AssertionError("unauthorized CONNECT reached gateway")

    with client, worker:
        client.sendall(request(line="CONNECT other.example:443 HTTP/1.1"))
        native._handle_client(worker, grant(), TOKEN, connect, threading.Event())
        assert client.recv(4096) == native._FORBIDDEN
    assert accesses == []


def test_gateway_denial_never_opens_tunnel():
    client, worker = socket.socketpair()
    host, relay = socket.socketpair()
    with client, worker, host, relay:
        # The synthetic upstream answers only with a standard CONNECT denial.
        host.sendall(native._FORBIDDEN)
        client.sendall(request())
        native._handle_client(worker, grant(), TOKEN, lambda: relay, threading.Event())
        assert client.recv(4096) == native._BAD_GATEWAY
        head = host.recv(4096)
        assert head == (
            f"CONNECT {AUTHORITY} HTTP/1.1\r\nHost: {AUTHORITY}\r\n"
            f"Proxy-Authorization: Bearer {TOKEN}\r\nConnection: close\r\n\r\n"
        ).encode("ascii")


def test_opaque_bidirectional_tunnel_and_no_client_header_forwarding():
    client, worker = socket.socketpair()
    host, relay = socket.socketpair()
    stop = threading.Event()
    entered = threading.Event()
    payload = bytes(range(256)) * 8
    with client, worker, host, relay:
        client.settimeout(3)
        host.settimeout(3)

        def connect():
            entered.set()
            return relay

        thread = threading.Thread(
            target=native._handle_client, args=(worker, grant(), TOKEN, connect, stop)
        )
        thread.start()
        try:
            client.sendall(request(headers=(f"Host: {AUTHORITY}", "User-Agent: do-not-copy")))
            assert entered.wait(2)
            forwarded = host.recv(4096)
            assert b"do-not-copy" not in forwarded
            assert forwarded.endswith(b"Connection: close\r\n\r\n")
            host.sendall(native._ESTABLISHED)
            assert client.recv(len(native._ESTABLISHED)) == native._ESTABLISHED
            client.sendall(payload)
            assert host.recv(len(payload)) == payload
            host.sendall(payload[::-1])
            assert client.recv(len(payload)) == payload[::-1]
        finally:
            stop.set()
            thread.join(timeout=4)
            assert not thread.is_alive()


def test_real_tls_hostname_verification_end_to_end(tmp_path):
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    # Temporary fixture certificate only; no OS trust-store modification.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(minutes=5))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "fixture.pem"
    key_path = tmp_path / "fixture-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    browser_tls = ssl.create_default_context(cafile=str(cert_path))
    assert browser_tls.check_hostname and browser_tls.verify_mode == ssl.CERT_REQUIRED
    client, worker = socket.socketpair()
    host, relay = socket.socketpair()
    stop = threading.Event()
    errors = []
    message = b"fixture request encrypted end-to-end"
    with client, worker, host, relay:
        client.settimeout(5)
        host.settimeout(5)

        def remote():
            try:
                head, extra = native._read_head(host, deadline=time.monotonic() + 3)
                assert not extra and head.startswith(f"CONNECT {AUTHORITY} ".encode())
                host.sendall(native._ESTABLISHED)
                with server_tls.wrap_socket(host, server_side=True) as secure:
                    assert secure.recv(4096) == message
                    secure.sendall(b"verified response")
            except Exception as error:
                errors.append(error)

        gateway_thread = threading.Thread(target=remote)
        proxy_thread = threading.Thread(
            target=native._handle_client, args=(worker, grant(), TOKEN, lambda: relay, stop)
        )
        gateway_thread.start()
        proxy_thread.start()
        try:
            client.sendall(request())
            head, extra = native._read_head(client, deadline=time.monotonic() + 3)
            assert head == native._ESTABLISHED and not extra
            with browser_tls.wrap_socket(client, server_hostname=HOST) as secure:
                assert secure.getpeercert()["subjectAltName"] == (("DNS", HOST),)
                secure.sendall(message)
                assert secure.recv(4096) == b"verified response"
        finally:
            stop.set()
            gateway_thread.join(timeout=6)
            proxy_thread.join(timeout=6)
            assert not gateway_thread.is_alive() and not proxy_thread.is_alive()
    assert errors == []
