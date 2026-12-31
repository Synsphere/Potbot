"""Real AF_UNIX websocket relay backed by a process fake, not an Xpra decoder.

This covers workspace lifecycle and browser ticket admission. The separate opt-in
acceptance test uses the real Xpra binary and Xdummy from its host packages.
"""

from __future__ import annotations

import json
import shutil
import socket
import struct
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from potbot.core_runtime import UI_BROWSER_ORIGINS
from potbot.tools.x11_workspace_server import (
    WorkspaceXServer,
    XpraBridgeError,
    create_app,
)


@pytest.fixture
def fake_xpra(tmp_path: Path) -> Path:
    executable = tmp_path / "fake-xpra"
    executable.write_text(
        r"""#!/usr/bin/env python3
import asyncio, hmac, os, pathlib, re, signal, socket, struct, subprocess, sys
import websockets
args=sys.argv[1:]
sockdir=pathlib.Path(next(arg.split('=',1)[1] for arg in args if arg.startswith('--socket-dir=')))
display=next(a[1:] for a in args if re.fullmatch(r':\d+',a))
pathlib.Path('/tmp/.X11-unix').mkdir(exist_ok=True)
x=socket.socket(socket.AF_UNIX)
xpath='/tmp/.X11-unix/X'+display
# Independently capture the local cookie once, as a server would on startup.
# Never echo authority data or reload credentials on requests.
authority = os.environ['XAUTHORITY']
records = subprocess.check_output(
    ['xauth', '-f', authority, 'nlist', ':' + display],
    stderr=subprocess.DEVNULL, timeout=5,
).splitlines()
local = [line.split()[-1] for line in records if line.startswith(b'0100 ')]
if len(local) != 1:
    raise RuntimeError('fake X11 local authority unavailable')
cookie = bytes.fromhex(local[0].decode('ascii'))
if len(cookie) != 16:
    raise RuntimeError('fake X11 invalid cookie length')
x.bind(xpath)
x.listen(8)

async def setup(reader, writer):
    # Only implement the X11 setup exchange used by the readiness probe;
    # this fake is not an X server or a general X11 protocol decoder.
    try:
        prefix = await asyncio.wait_for(reader.readexactly(12), 2)
        endian = {b'l': '<', b'B': '>'}.get(prefix[:1])
        if endian is None:
            return
        major, minor, name_len, data_len, _ = struct.unpack(endian + 'HHHHH', prefix[2:])
        if name_len > 64 or data_len > 64:
            return
        name = await asyncio.wait_for(reader.readexactly((name_len + 3) & ~3), 2)
        data = await asyncio.wait_for(reader.readexactly((data_len + 3) & ~3), 2)
        ok = (major == 11 and minor == 0
              and name[:name_len] == b'MIT-MAGIC-COOKIE-1'
              and hmac.compare_digest(data[:data_len], cookie))
        # Minimal setup header: success only for the exact server cookie.
        # The application reads this header only, never decodes setup data.
        writer.write(struct.pack(endian + 'BBHHH', int(ok), 0, 11, 0, 0))
        await writer.drain()
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, OSError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

async def echo(conn):
 async for msg in conn:
  await conn.send(msg)
async def run():
 async with await asyncio.start_unix_server(setup, sock=x):
  async with websockets.unix_serve(echo,str(sockdir/'xpra.sock'),subprotocols=['binary']):
   stop=asyncio.Event()
   asyncio.get_running_loop().add_signal_handler(signal.SIGTERM,stop.set)
   await stop.wait()
asyncio.run(run())
x.close(); pathlib.Path(xpath).unlink(missing_ok=True)
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable


def require_xauth() -> None:
    if shutil.which("xauth") is None:
        pytest.skip("xauth is required for private workspace cookie tests")


def test_xpra_owned_display_and_binary_ws_relay(tmp_path: Path, fake_xpra: Path) -> None:
    require_xauth()
    root = tmp_path / "sandbox"
    root.mkdir()
    workspace = uuid4()
    server = WorkspaceXServer(workspace, root, xpra_executable=str(fake_xpra))
    server.start()
    try:
        assert server.display.startswith(":")
        assert server.socket_path.is_socket()
        assert server.xpra_protocol_socket.is_socket()
        assert server.environment()["DISPLAY"] == server.display
        assert server.sandbox_mount_plan()["mounts"][0]["source"] == str(server.socket_path)
        assert str(server.xpra_protocol_socket) not in json.dumps(server.sandbox_mount_plan())
        assert server._xpra is not None
        command = " ".join(server._xpra.command())
        assert "seamless" in command and "--html=on" in command
        assert "--use-display=no" in command
        assert "--sync-xvfb" not in command
        assert "Xvfb " not in command

        app = create_app(server, "a" * 48, "http://127.0.0.1:3100")
        with TestClient(app) as client:
            assert client.post("/v1/xpra/tickets").status_code == 401
            admission = client.post(
                "/v1/xpra/tickets", headers={"Authorization": "Bearer " + "a" * 48}
            )
            assert admission.status_code == 200
            data = admission.json()
            assert data["workspaceId"] == str(workspace)
            assert data["expiresInSeconds"] == 30
            with client.websocket_connect(
                "/v1/xpra/ws?ticket=" + data["ticket"],
                headers={"Origin": "http://127.0.0.1:3100"},
                subprotocols=["binary"],
            ) as ws:
                assert ws.accepted_subprotocol == "binary"
                ws.send_bytes(b"\x50\x00Xpra binary frame")
                assert ws.receive_bytes() == b"\x50\x00Xpra binary frame"
            assert not server.consume_ticket(data["ticket"])
        metadata = json.loads(server.session_file.read_text())
        assert metadata["transport"] == "xpra-native-binary"
        assert "xpra.sock" not in server.session_file.read_text()
    finally:
        server.stop()
    assert not server.session_file.exists()
    assert not server.auth_file.exists()


def test_fake_display_rejects_absent_or_wrong_authority(tmp_path: Path, fake_xpra: Path) -> None:
    require_xauth()
    root = tmp_path / "authenticated"
    root.mkdir()
    server = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    server.start()
    try:
        records = subprocess.check_output(
            ["xauth", "-f", str(server.auth_file), "nlist", server.display],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).splitlines()
        cookie = bytes.fromhex(
            next(line.split()[-1].decode("ascii") for line in records if line.startswith(b"0100 "))
        )
        wrong_cookie = bytes([cookie[0] ^ 1]) + cookie[1:]
        name = b"MIT-MAGIC-COOKIE-1"
        for auth_name, auth_data, expected in (
            (b"", b"", 0),
            (name, wrong_cookie, 0),
            (name, cookie, 1),
        ):
            request = b"l\0" + struct.pack("<HHHHH", 11, 0, len(auth_name), len(auth_data), 0)
            request += auth_name + b"\0" * (-len(auth_name) % 4)
            request += auth_data + b"\0" * (-len(auth_data) % 4)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(3)
                connection.connect(str(server.socket_path))
                connection.sendall(request)
                with connection.makefile("rb") as reply:
                    setup = reply.read(8)
            assert len(setup) == 8 and setup[0] == expected
    finally:
        server.stop()
    assert not server.auth_file.exists()


def test_distinct_workspaces_have_distinct_displays_and_tokens(
    tmp_path: Path, fake_xpra: Path
) -> None:
    require_xauth()
    roots = [tmp_path / x for x in ("first", "second")]
    for root in roots:
        root.mkdir()
    servers = [WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra)) for root in roots]
    try:
        for server in servers:
            server.start()
        assert servers[0].display != servers[1].display
        assert servers[0].xpra_protocol_socket != servers[1].xpra_protocol_socket
        ticket = servers[0].ticket()
        assert not servers[1].consume_ticket(ticket)
        assert servers[0].consume_ticket(ticket)
        assert not servers[0].consume_ticket(ticket)
    finally:
        for server in reversed(servers):
            server.stop()


def test_xpra_session_refuses_a_second_owner(tmp_path: Path, fake_xpra: Path) -> None:
    require_xauth()
    root = tmp_path / "single"
    root.mkdir()
    first = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    second = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    first.start()
    try:
        with pytest.raises(XpraBridgeError, match="another Xpra session"):
            second.start()
    finally:
        first.stop()
        second.stop()


def test_clean_stop_allows_restarting_the_same_workspace(tmp_path: Path, fake_xpra: Path) -> None:
    require_xauth()
    root = tmp_path / "restart"
    root.mkdir()
    session = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    session.start()
    first_socket = session.xpra_protocol_socket
    session.stop()
    assert not first_socket.exists()  # dead Xpra sockets must not block clean restart
    assert not session.session_file.exists()
    assert list((root / ".potbot" / "x11").glob("xpra-*.log"))
    session.start()
    assert session.display.startswith(":")
    session.stop()


@pytest.mark.parametrize("origin", ["http://127.0.0.1:3100", "http://localhost:3100"])
def test_managed_browser_origins_keep_websocket_tickets_single_use(
    tmp_path: Path, fake_xpra: Path, origin: str
) -> None:
    from starlette.websockets import WebSocketDisconnect

    require_xauth()
    root = tmp_path / "rejected"
    root.mkdir()
    server = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    server.start()
    try:
        app = create_app(server, "c" * 48, UI_BROWSER_ORIGINS)
        with TestClient(app) as client:
            assert client.get("/v1/xpra/status").status_code == 401
            status = client.get("/v1/xpra/status", headers={"Authorization": "Bearer " + "c" * 48})
            assert status.json() == {
                "workspaceId": str(server.workspace_id),
                "available": True,
                "transport": "xpra-native-binary",
                "windowPresentation": "dockview",
                "xpraReadOnly": False,
                "agentPrivateDisplaysEnabled": False,
            }
            secret = server.ticket()
            endpoint = "/v1/xpra/ws?ticket=" + secret
            for headers in (
                {},
                {"Origin": "https://untrusted.example"},
                {"Origin": "http://localhost:3101"},
            ):
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect(endpoint, headers=headers) as connection:
                        connection.receive_bytes()
            # Invalid origins must not consume a ticket issued for the workbench.
            with client.websocket_connect(
                endpoint, headers={"Origin": origin}, subprotocols=["binary"]
            ) as connection:
                assert connection.accepted_subprotocol == "binary"
                connection.send_bytes(b"accept")
                assert connection.receive_bytes() == b"accept"
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(endpoint, headers={"Origin": origin}) as connection:
                    connection.receive_bytes()
    finally:
        server.stop()


def test_restart_rejects_unknown_socket_directory_files(tmp_path: Path, fake_xpra: Path) -> None:
    """Clean Xpra recovery must never delete another tenant's arbitrary files."""
    require_xauth()
    root = tmp_path / "orphan-safe"
    root.mkdir()
    server = WorkspaceXServer(uuid4(), root, xpra_executable=str(fake_xpra))
    server.start()
    xpra = server._xpra
    assert xpra is not None
    server.stop()
    xpra.socket_dir.mkdir(parents=True, exist_ok=True)
    unknown = xpra.socket_dir / "unrelated-file"
    unknown.write_text("keep this file", encoding="utf-8")
    from potbot.tools.xpra_seamless import XpraSessionError

    with pytest.raises(XpraSessionError, match="operator reconciliation"):
        server.start()
    assert unknown.read_text(encoding="utf-8") == "keep this file"
    unknown.unlink()
    server.start()
    server.stop()


@pytest.mark.parametrize("state", ("inactive", "abandoned_socket", "foreign", "listening"))
def test_restart_reconciles_only_an_inactive_owned_display_receipt(
    tmp_path: Path, fake_xpra: Path, state: str
) -> None:
    require_xauth()
    root = tmp_path / "receipt"
    root.mkdir()
    workspace = uuid4()
    first = WorkspaceXServer(workspace, root, xpra_executable=str(fake_xpra))
    second = WorkspaceXServer(workspace, root, xpra_executable=str(fake_xpra))
    first.start()
    receipt = json.loads(first.session_file.read_bytes())
    authority = first.auth_file.read_bytes()
    ticket = first.ticket()
    address = str(first.socket_path)
    first.stop()
    if state == "foreign":
        receipt["workspace_id"] = str(uuid4())
    previous = json.dumps(receipt).encode()
    first.session_file.write_bytes(previous)
    first.session_file.chmod(0o600)
    first.auth_file.write_bytes(authority)
    first.auth_file.chmod(0o600)

    if state == "abandoned_socket":
        with socket.socket(socket.AF_UNIX) as abandoned:
            abandoned.bind(address)
    with socket.socket(socket.AF_UNIX) as listener:
        if state == "listening":
            listener.bind("\0" + address)
            listener.listen()
        try:
            if state in ("inactive", "abandoned_socket"):
                second.start()
                assert second.xpra_protocol_socket.is_socket()
                if state == "abandoned_socket":
                    assert str(second.socket_path) != address
                    assert Path(address).is_socket()
                assert second.auth_file.read_bytes() != authority
                assert not second.consume_ticket(ticket)
            else:
                with pytest.raises(XpraBridgeError, match="requires reconciliation"):
                    second.start()
                assert second.session_file.read_bytes() == previous
                assert second.auth_file.read_bytes() == authority
        finally:
            second.stop()
            if state == "abandoned_socket":
                Path(address).unlink()
