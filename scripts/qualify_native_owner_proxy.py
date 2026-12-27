#!/usr/bin/env python3
"""Developer-only native owner proxy qualification. Synthetic TLS; no accounts."""

from __future__ import annotations

import argparse
import json
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from potbot.tools import native_owner_browser as native
from potbot.tools.temporary import TemporaryDirectory

HOST = "fixture.example"
AUTHORITY = HOST + ":443"
TOKEN = "fixture_token_" + "a" * 32


def inside(directory: Path, parent: tuple[int, int]) -> None:
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, timeout=10)
    native.verify_private_namespace(parent)
    socket_path = directory / "fixture.sock"
    # Fixture-only substitution; production constructor uses its exact mount.
    native._EGRESS_SOCKET = socket_path
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(directory / "certificate.pem", directory / "key.pem")
    client_tls = ssl.create_default_context(cafile=str(directory / "certificate.pem"))
    errors: list[str] = []
    requests = []
    payload = b"native owner fixture TLS"
    done = threading.Event()

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gateway:
        gateway.bind(str(socket_path))
        gateway.listen(2)
        gateway.settimeout(10)

        def host_fixture() -> None:
            try:
                with gateway.accept()[0] as peer:
                    head, extra = native._read_head(peer, deadline=time.monotonic() + 5)
                    assert not extra
                    requests.append(head)
                    assert head == (
                        f"CONNECT {AUTHORITY} HTTP/1.1\r\nHost: {AUTHORITY}\r\n"
                        f"Proxy-Authorization: Bearer {TOKEN}\r\nConnection: close\r\n\r\n"
                    ).encode("ascii")
                    peer.sendall(native._ESTABLISHED)
                    with server_tls.wrap_socket(peer, server_side=True) as secure:
                        assert secure.recv(4096) == payload
                        secure.sendall(b"verified fixture")
            except Exception as error:
                errors.append(type(error).__name__)
            finally:
                done.set()

        thread = threading.Thread(target=host_fixture, daemon=True)
        thread.start()
        grant = native.NativeOwnerGrant(uuid4(), HOST, (HOST,), time.time() + 45)
        proxy = native.NativeOwnerProxy(grant, TOKEN, parent)
        proxy.start()
        try:
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as denied:
                denied.sendall(
                    b"CONNECT denied.example:443 HTTP/1.1\r\nHost: denied.example:443\r\n\r\n"
                )
                assert denied.recv(4096) == native._FORBIDDEN
            assert not requests
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as browser:
                browser.sendall(
                    f"CONNECT {AUTHORITY} HTTP/1.1\r\nHost: {AUTHORITY}\r\n\r\n".encode()
                )
                head, extra = native._read_head(browser, deadline=time.monotonic() + 5)
                assert head == native._ESTABLISHED and not extra
                with client_tls.wrap_socket(browser, server_hostname=HOST) as secure:
                    assert secure.getpeercert()["subjectAltName"] == (("DNS", HOST),)
                    secure.sendall(payload)
                    assert secure.recv(4096) == b"verified fixture"
            assert done.wait(6)
            assert not errors and len(requests) == 1
        finally:
            proxy.close()
            thread.join(timeout=6)
    print(
        json.dumps(
            {
                "private_network_namespace": True,
                "loopback_only": True,
                "unapproved_host_blocked_before_gateway": True,
                "normal_tls_hostname_verification": True,
                "opaque_tls_response_verified": True,
                "gateway_connections": 1,
                "external_requests": 0,
            },
            sort_keys=True,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inside", type=Path)
    parser.add_argument("--parent-device", type=int)
    parser.add_argument("--parent-inode", type=int)
    args = parser.parse_args()
    if args.inside:
        assert args.parent_device is not None and args.parent_inode is not None
        inside(args.inside, (args.parent_device, args.parent_inode))
        return
    parent = native.network_namespace_identity()
    try:
        native.verify_private_namespace(parent)
    except ValueError:
        pass
    else:
        raise AssertionError("host namespace was incorrectly admitted")
    with TemporaryDirectory(prefix="potbot-native-owner-fixture-", dir=Path("/tmp")) as root:
        directory = Path(root)
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                f"/CN={HOST}",
                "-addext",
                f"subjectAltName=DNS:{HOST}",
                "-keyout",
                str(directory / "key.pem"),
                "-out",
                str(directory / "certificate.pem"),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        subprocess.run(
            [
                "unshare",
                "--net",
                "--fork",
                sys.executable,
                str(Path(__file__).resolve()),
                "--inside",
                root,
                "--parent-device",
                str(parent[0]),
                "--parent-inode",
                str(parent[1]),
            ],
            check=True,
            timeout=60,
        )


if __name__ == "__main__":
    main()
