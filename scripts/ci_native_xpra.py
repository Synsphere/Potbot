"""Disposable real Xpra/Xorg/Qt/input acceptance with synthetic route admission."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import pwd
import queue
import secrets
import shutil
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4


def command(*argv):
    return subprocess.run(argv, check=True, capture_output=True, timeout=30).stdout


@contextmanager
def native_transport(python, display, root):
    """Own disposable Syn enrollment separately from the measured Xpra runtime."""
    metadata, done = root / "native-route.json", root / "native-route-done.json"
    process = subprocess.Popen(
        [
            "/usr/bin/dbus-run-session",
            "--",
            str(python),
            "-I",
            "-B",
            str(Path.cwd() / "scripts/ci_native_xpra_syn.py"),
            "--python",
            str(python),
            "--syn-scripts",
            str(Path.cwd() / ".potbot/native-xpra-syn/scripts"),
            "--metadata",
            str(metadata),
            "--done",
            str(done),
            "--workspace",
            display.profile.value["workspace_id"],
            "--target-node",
            display.profile.value["node_id"],
        ],
        stdin=subprocess.DEVNULL,
    )
    completed = False
    try:
        deadline = time.monotonic() + 120
        selected = None
        while time.monotonic() < deadline:
            assert process.poll() is None, "Disposable native Syn fixture exited before its handoff"
            if metadata.exists():
                info = metadata.lstat()
                assert metadata.resolve(strict=True) == metadata and info.st_uid == 0
                assert not info.st_mode & 0o077 and 0 < info.st_size <= 65536
                try:
                    selected = json.loads(metadata.read_bytes())
                except json.JSONDecodeError:
                    pass  # The private writer may still be completing its first record.
                else:
                    assert selected["profile"] == "syn.native-route-fixture/1"
                    assert selected["workspace_id"] == display.profile.value["workspace_id"]
                    assert selected["node_ids"][1] == display.profile.value["node_id"]
                    break
            time.sleep(0.02)
        assert selected is not None, "Native transport handoff deadline exceeded"
        yield selected
        completed = True
    finally:
        temporary = done.with_suffix(".pending")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as writer:
            writer.write(
                json.dumps(
                    {"result": "passed" if completed else "failed", "native_Syn_stream": completed}
                ).encode()
            )
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, done)
        try:
            process.wait(45)
        except subprocess.TimeoutExpired:
            import signal

            process.send_signal(signal.SIGINT)
            process.wait(30)
            raise AssertionError(
                "Disposable native fixture exceeded its cleanup deadline"
            ) from None
        if completed:
            assert process.returncode == 0, (
                "Native transport fixture did not verify its owned cleanup"
            )


def qt_acceptance(display, project, output, native=None):
    """Compose real Home leases, target stream and Qt with synthetic route admission."""
    from uuid import UUID

    from potbot.controller.remote_applications import RemoteApplications
    from potbot.domain.auth import WorkspaceContext
    from potbot.domain.errors import ScopeDeniedError
    from potbot.domain.remote_execution import TargetAuthority
    from potbot.domain.remote_workspaces import WorkspaceControlGrant
    from potbot.tools.native_gui_stream import NativeGuiStream
    from potbot.tools.remote_workspace_runner import control_lease

    home_workspace, home_node, principal, request, connection = (uuid4() for _ in range(5))
    sender = "ab" * 32
    if native is not None:
        home_node = UUID(native["node_ids"][0])
        sender = native["node_hashes"][0]
    context = WorkspaceContext(home_workspace, principal)
    target_workspace, target_node = (
        UUID(display.profile.value[key]) for key in ("workspace_id", "node_id")
    )
    grant = WorkspaceControlGrant(
        id=uuid4(),
        workspace_id=target_workspace,
        issuer_principal_id=uuid4(),
        source_workspace_id=home_workspace,
        principal_id=principal,
        permissions=("apps.view", "apps.input"),
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
        revision=1,
        revocation_generation=1,
    )
    authority = TargetAuthority(target_workspace, target_node, home_workspace, home_node, sender)
    stream = NativeGuiStream(
        display,
        lambda lease, permission: control_lease(
            lease, authority, sender, grant, permission=permission
        ),
    )
    profile = SimpleNamespace(
        context=context,
        sha256="ed" * 32,
        value={
            "workspace_id": str(home_workspace),
            "principal_id": str(principal),
            "source_node_id": str(home_node),
            "node_id": str(target_node),
            "target_workspace_id": str(target_workspace),
        },
    )

    class DirectFixtureRoute:
        def grant(self):
            return grant

        def call(self, method, params):
            if method == "stream.open":
                result = stream.open(params["streamId"], params["guiEpoch"], params["lease"])
            elif method in {"stream.input", "stream.exchange"}:
                result = getattr(stream, method.split(".")[1])(params)
            elif method == "stream.close":
                result = stream.close(params["streamId"], params["lease"])
            else:
                raise ScopeDeniedError("No other fixture route method is admitted")
            return SimpleNamespace(result=result)

    home = RemoteApplications(None)
    route = DirectFixtureRoute()
    native_stopped, native_errors = threading.Event(), []
    native_worker = None
    metrics = {
        "calls": 0,
        "exchange_calls": 0,
        "roundtrip_seconds": 0.0,
        "max_roundtrip_seconds": 0.0,
        "received_base64_characters": 0,
    }
    if native is not None:
        from syn_client.remote_rpc import Endpoint, NativeCarrier

        metrics["carrier_operations"] = {}

        class MeasuredCarrier(NativeCarrier):
            def __init__(self, side, **options):
                super().__init__(**options)
                self.side = side

            def exchange(self, operation, payload=None):
                started = time.monotonic()
                try:
                    return super().exchange(operation, payload)
                finally:
                    row = metrics["carrier_operations"].setdefault(
                        self.side + "." + operation, {"calls": 0, "seconds": 0.0}
                    )
                    row["calls"] += 1
                    row["seconds"] += time.monotonic() - started

        endpoints = [
            Endpoint(
                MeasuredCarrier(
                    "home" if index == 0 else "target",
                    **{**options, "socket_path": Path(options["socket_path"])},
                ),
                peer_boots=native["peer_boots"],
                poll_interval=0.001,
            )
            for index, options in enumerate(native["carriers"])
        ]
        dispatch = route.call

        def handle_native(method, params, receipt):
            assert receipt["envelope"]["header"]["node"] == native["node_hashes"][0]
            try:
                return dispatch(method, params).result
            except Exception as error:
                print(
                    json.dumps(
                        {
                            "native_fixture_target_method": method,
                            "error": type(error).__name__,
                            "detail": str(error) if isinstance(error, ScopeDeniedError) else None,
                        }
                    ),
                    flush=True,
                )
                raise

        def serve_native():
            try:
                while not native_stopped.is_set():
                    endpoints[1].serve_once(handle_native)
                    native_stopped.wait(0.001)
            except Exception as error:
                native_errors.append(type(error).__name__)

        class NativeFixtureRoute(DirectFixtureRoute):
            def call(self, method, params):
                started = time.monotonic()
                reply = endpoints[0].call(native["node_hashes"][1], method, params, timeout=5)
                elapsed = time.monotonic() - started
                metrics["calls"] += 1
                metrics["roundtrip_seconds"] += elapsed
                metrics["max_roundtrip_seconds"] = max(metrics["max_roundtrip_seconds"], elapsed)
                if method == "stream.exchange":
                    metrics["exchange_calls"] += 1
                    metrics["received_base64_characters"] += len(reply.result.get("data", ""))
                assert reply.packet["ok"] is True, (
                    "Native fixture refused " + method + ": " + str(reply.result.get("code"))
                )
                assert (
                    reply.native_receipt["envelope"]["header"]["node"] == native["node_hashes"][1]
                )
                return reply

        route = NativeFixtureRoute()
        native_worker = threading.Thread(target=serve_native, name="native-xpra-ci-syn-target")
    home._route = lambda selected, original: (
        ({"receipt": {"connectionId": str(connection)}}, profile, route)
        if selected == context and original == str(request)
        else (_ for _ in ()).throw(ScopeDeniedError("Foreign fixture scope"))
    )
    token = secrets.token_urlsafe(32)
    origin = "http://127.0.0.1:3100"

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *unused):
            pass

        def send(self, payload, status=200):
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self):
            return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token)

        def do_GET(self):
            if not self.authorized():
                self.send({}, 403)
            elif self.path == "/scope":
                self.send(
                    {
                        "workspaceId": str(home_workspace),
                        "principalId": str(principal),
                        "nodeId": str(target_node),
                        "guiEpoch": display.snapshot()["guiEpoch"],
                        "nativeSyn": native is not None,
                    }
                )
            elif self.path == "/evidence":
                self.send({"oneKeys": (project / "one-keys").read_text()})
            else:
                self.send({}, 404)

        def do_POST(self):
            operation = self.path.removeprefix("/")
            if not self.authorized() or operation not in {"open", "input", "exchange", "detach"}:
                self.send({}, 403)
                return
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                self.send({}, 413)
                return
            try:
                value = json.loads(self.rfile.read(length))
                if operation == "open":
                    result = home.open(context, str(request), value["guiEpoch"], origin)
                else:
                    result = getattr(home, operation)(context, str(request), value, origin)
                self.send(result)
            except Exception:
                import traceback

                traceback.print_exc()
                self.send({"error": "fixture_operation_failed"}, 409)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    thread = threading.Thread(target=server.serve_forever, name="native-xpra-ci-gateway")
    stopped = threading.Event()

    def watchdog():
        while not stopped.wait(0.25):
            with home.lock:
                stream.tick()

    watcher = threading.Thread(target=watchdog, name="native-xpra-ci-watchdog")
    thread.start()
    watcher.start()
    runner = pwd.getpwuid(Path.cwd().stat().st_uid)
    assert runner.pw_uid != 0
    output.mkdir(parents=True)
    os.chown(output, runner.pw_uid, runner.pw_gid)
    profiler = None
    try:
        if native_worker is not None:
            native_worker.start()
            pid = native["node_pids"][1]
            assert type(pid) is int and pid > 1
            assert Path("/proc", str(pid)).stat().st_uid == native["carriers"][1]["owner_uid"]
            profiler = subprocess.Popen(
                [
                    "/usr/local/bin/py-spy",
                    "record",
                    "--pid",
                    str(pid),
                    "--duration",
                    "15",
                    "--rate",
                    "100",
                    "--idle",
                    "--format",
                    "speedscope",
                    "--output",
                    str(output / "native-target-profile.json"),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        completed = subprocess.run(
            [
                "/usr/sbin/runuser",
                "-u",
                runner.pw_name,
                "--",
                "/usr/bin/env",
                "GITHUB_ACTIONS=true",
                "PYTHONPATH=" + str(Path.cwd() / "src") + ":" + str(Path.cwd()),
                "POTBOT_XPRA_CI_GATEWAY=http://127.0.0.1:" + str(server.server_port) + "/",
                "POTBOT_XPRA_CI_TOKEN=" + token,
                "xvfb-run",
                "-a",
                str(Path.cwd() / ".venv/bin/python"),
                str(Path.cwd() / "scripts/ci_native_xpra_viewer_qt.py"),
                "--output",
                str(output),
            ],
            check=False,
            timeout=150,
        )
        # Do not serialize the one-use private gateway token in argv on failure.
        assert completed.returncode == 0, "Actual Qt/Xpra acceptance process failed"
        assert json.loads((output / "actual-xpra-client.json").read_bytes())[
            "actual_Qt_HTML5_decode"
        ]
    finally:
        stopped.set()
        watcher.join(3)
        server.shutdown()
        server.server_close()
        thread.join(3)
        native_stopped.set()
        if native_worker is not None:
            native_worker.join(5)
            print(json.dumps({"native_fixture_rpc_metrics": metrics}), flush=True)
            assert not native_worker.is_alive() and not native_errors, native_errors
        stream.fence()
        if profiler is not None:
            try:
                profiler.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                profiler.terminate()
                profiler.communicate(timeout=5)
                raise AssertionError(
                    "Disposable native profiler exceeded its owned deadline"
                ) from None
            assert profiler.returncode == 0, "Disposable native stack sampling failed"
    assert not watcher.is_alive() and not thread.is_alive()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--native-syn-python", type=Path)
    args = parser.parse_args()
    assert os.getuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("POTBOT_NATIVE_REMOTE_CI") == "1"
    import xpra
    from xpra.net import compression, packet_encoding
    from xpra.net.bytestreams import SocketConnection
    from xpra.net.protocol.socket_handler import SocketProtocol
    from xpra.os_util import gi_import

    from potbot.domain.remote_applications import LAUNCH
    from potbot.tools import native_xpra_guard
    from potbot.tools.native_applications import NativeApplications
    from potbot.tools.native_gui import NativeGui, NativeGuiProfile
    from potbot.tools.native_remote_services import canonical
    from potbot.tools.native_workspace_executor import NativeOperation, SystemdNativeExecutor
    from potbot.tools.remote_effect_journal import EffectJournal

    assert xpra.__version__ == "6.5.6"
    # The standalone protocol fixture bypasses Xpra CLI network initialization.
    packet_encoding.init_all()
    compression.init_all()
    GLib = gi_import("GLib")
    context = GLib.MainContext.default()
    workspace, node = uuid4(), uuid4()
    root = Path("/var/lib/potbot-xpra-ci-" + uuid4().hex[:12])
    root.mkdir(mode=0o755)
    project, gui_home = root / "workspace", root / "display"
    project.mkdir(mode=0o700)
    gui_home.mkdir(mode=0o700)
    accounts = []
    display = apps = protocol = None
    from contextlib import ExitStack
    from runpy import run_path

    assignment = ExitStack()
    assigned_target = run_path(str(Path(__file__).with_name("ci_remote_assignment.py")))[
        "assigned_target"
    ]
    unit = "potbot-nr-" + node.hex[:16] + "-gui.service"
    sessions = []

    def drive(seconds=0.05):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            while context.pending():
                context.iteration(False)
            time.sleep(0.005)

    def wait(predicate, seconds=20):
        until = time.monotonic() + seconds
        last = None
        while time.monotonic() < until:
            try:
                value = predicate()
                if value:
                    return value
            except (FileNotFoundError, RuntimeError, ValueError) as error:
                last = type(error).__name__
            drive()
        raise AssertionError("Native Xpra acceptance exceeded its deadline: " + str(last))

    def create_account(name, home):
        command(
            "/usr/sbin/useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            str(home),
            "--shell",
            "/usr/sbin/nologin",
            name,
        )
        user = pwd.getpwnam(name)
        accounts.append(user)
        os.chown(home, user.pw_uid, user.pw_gid)
        return user

    def connect():
        selected = display.snapshot()
        raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        raw.connect(selected["socket"])
        connection = SocketConnection(
            raw, raw.getsockname(), raw.getpeername(), selected["socket"], "socket"
        )
        packets, outgoing = queue.Queue(maxsize=256), queue.Queue(maxsize=256)

        def packet_source():
            try:
                packet = outgoing.get_nowait()
            except queue.Empty:
                return (), True, False
            return packet, True, not outgoing.empty()

        selected_protocol = SocketProtocol(
            connection, lambda _protocol, packet: packets.put(packet), packet_source
        )

        def send(packet):
            outgoing.put_nowait(packet)
            selected_protocol.source_has_more()

        selected_protocol.enable_encoder("rencodeplus")
        selected_protocol.enable_compressor("none")
        selected_protocol.max_packet_size = 8 * 1024**2
        selected_protocol.start()
        send(
            [
                "hello",
                {
                    "version": "6.5.6",
                    "uuid": uuid4().hex,
                    "client_type": "Python/NativeAcceptance",
                    "windows": True,
                    "keyboard": True,
                    "mouse": True,
                    "readonly": False,
                    "desktop_size": (1024, 768),
                    "encoding": "rgb",
                    "encodings": ("rgb", "png"),
                    "encodings.core": ("rgb24", "rgb32", "png"),
                    "rgb_formats": ("RGB", "RGBA", "RGBX"),
                    "encoders": ("rencodeplus",),
                    "rencodeplus": True,
                    "compressors": (),
                    "keymap": {"layout": "us", "keycodes": ((97, "a", 38, 0, 0),)},
                    "wants": ("features", "display", "encodings"),
                    "aliases": {},
                },
            ]
        )
        windows, draws = {}, set()

        def receive():
            while not packets.empty():
                packet = packets.get_nowait()
                kind = str(packet[0])
                if kind == "new-window":
                    metadata = packet[6]
                    title = metadata.get("title", metadata.get(b"title", ""))
                    if isinstance(title, bytes):
                        title = title.decode("utf-8")
                    if title.startswith("Potbot native CI "):
                        windows[title] = int(packet[1])
                        send(["map-window", *packet[1:6], {}])
                elif kind == "draw":
                    draws.add(int(packet[1]))
                    send(["damage-sequence", packet[8], packet[1], packet[4], packet[5], 0])
                elif kind in {"disconnect", "connection-lost", "invalid", "gibberish"}:
                    raise AssertionError("The actual native Xpra protocol disconnected: " + kind)
            return len(windows) == 2 and all(value in draws for value in windows.values())

        wait(receive)
        return selected_protocol, windows, receive, send

    try:
        worker = create_account("potbot-w-" + workspace.hex[:16], project)
        gui_user = create_account("potbot-g-" + workspace.hex[:16], gui_home)
        guard_probe = root / "diagnostic-guard.py"
        guard_probe.write_text(
            "import runpy,sys,traceback\n"
            "def observe(frame,event,arg):\n"
            "    if event=='exception' and frame.f_code.co_name in ('main','install_guard') and frame.f_code.co_filename.endswith('/potbot/tools/native_xpra_guard.py'):\n"
            "        traceback.print_exception(*arg)\n"
            "        if frame.f_code.co_name=='install_guard':\n"
            "            print('Missing actual guard hooks:',[name for name in frame.f_locals.get('required',()) if not callable(getattr(frame.f_locals.get('server_class'),name,None))])\n"
            "    return observe\n"
            "sys.settrace(observe)\n"
            "runpy.run_module('potbot.tools.native_xpra_guard',run_name='__main__')\n",
            encoding="utf-8",
        )
        guard_probe.chmod(0o444)
        profile = NativeGuiProfile.parse(
            {
                "profile": "potbot.native-gui/1",
                "workspace_id": str(workspace),
                "node_id": str(node),
                "environment_sha256": "11" * 32,
                "account": gui_user.pw_name,
                "uid": gui_user.pw_uid,
                "gid": gui_user.pw_gid,
                "home": str(gui_home),
                "workspace_gid": worker.pw_gid,
                "system_python": "/usr/bin/python3",
                "guard_entrypoint": str(guard_probe),
                "xpra_version": "6.5.6",
                "max_session_seconds": 600,
            }
        )
        profile_path = root / "gui.json"
        profile_path.write_bytes(canonical(profile.value))
        profile_path.chmod(0o444)
        display = NativeGui(profile)
        launcher = root / "diagnostic-launcher.py"
        # Exercise the real CLI unchanged. Its public failure remains generic;
        # this disposable, synthetic-only wrapper retains the exception in the
        # owned CI journal before the CLI catches it. No production flag opens
        # diagnostic disclosure or changes custody/permission checks.
        launcher.write_text(
            "import runpy,sys,traceback\n"
            "def observe(frame,event,arg):\n"
            "    if event=='exception' and frame.f_code.co_name=='main' and frame.f_code.co_filename.endswith('/potbot/tools/native_gui_service.py'):\n"
            "        traceback.print_exception(*arg)\n"
            "    return observe\n"
            "sys.settrace(observe)\n"
            "sys.argv=['native_gui_service','--profile',"
            + repr(str(profile_path))
            + ",'--profile-sha256',"
            + repr(profile.sha256)
            + "]\n"
            "runpy.run_module('potbot.tools.native_gui_service',run_name='__main__')\n",
            encoding="utf-8",
        )
        launcher.chmod(0o444)
        command(
            "/usr/bin/systemd-run",
            "--quiet",
            "--unit=" + unit,
            "--uid=" + str(gui_user.pw_uid),
            "--gid=" + str(gui_user.pw_gid),
            "--property=Type=exec",
            "--property=KillMode=control-group",
            "--property=TimeoutStopSec=5",
            "--property=MemoryMax=1073741824",
            "--setenv=HOME=" + str(gui_home),
            "--",
            "/usr/bin/python3",
            "-I",
            "-B",
            str(launcher),
        )
        snapshot = wait(display.snapshot)
        script = root / "application.py"
        script.write_text(
            """import os,pathlib,sys,tkinter as tk
name=sys.argv[1]
events=pathlib.Path(name+'-keys')
events.write_text('')
pathlib.Path(name+'-uid').write_text(str(os.getuid()))
window=tk.Tk();window.title('Potbot native CI '+name);window.geometry('320x180')
window.configure(background='#18b56b' if name=='one' else '#4169e1')
tk.Label(window,text='Actual Xorg/Xpra application '+name).pack()
window.bind('<KeyPress>',lambda event:events.open('a').write(event.char))
window.mainloop()
""",
            encoding="utf-8",
        )
        script.chmod(0o444)
        executable = Path("/usr/bin/python3").resolve(strict=True)
        operations = tuple(
            NativeOperation(
                ("a1" if index == 0 else "a2") * 32,
                ("b1" if index == 0 else "b2") * 32,
                profile.value["environment_sha256"],
                "apps.launch",
                (str(executable), "-I", "-B", str(script), label),
                hashlib.sha256(executable.read_bytes()).hexdigest(),
                30,
                128 * 1024**2,
                100,
            )
            for index, label in enumerate(("one", "two"))
        )
        source_workspace, source_node = uuid4(), uuid4()
        control = assignment.enter_context(
            assigned_target(
                project,
                worker,
                workspace,
                node,
                source_workspace,
                source_node,
                profile.value["environment_sha256"],
            )
        )
        executor = SystemdNativeExecutor(
            EffectJournal(root / "spool"),
            control=control,
            workspace_id=workspace,
            project_root=project,
            account=worker.pw_name,
            uid=worker.pw_uid,
            gid=worker.pw_gid,
            operations=operations,
            memory_capacity_bytes=256 * 1024**2,
            max_concurrent=2,
        )
        apps = NativeApplications(executor, display, max_session_seconds=600)
        now = datetime.now(UTC)
        for operation in operations:
            value = {
                "schema": LAUNCH,
                "sessionId": str(uuid4()),
                "operationId": operation.operation_id,
                "installationSha256": operation.installation_sha256,
                "environmentSha256": operation.environment_sha256,
                "guiEpoch": snapshot["guiEpoch"],
                "lease": {
                    "schema": "potbot.remote-control-lease/1",
                    "leaseId": str(uuid4()),
                    "sourceWorkspaceId": str(source_workspace),
                    "sourceNodeId": str(source_node),
                    "targetWorkspaceId": str(workspace),
                    "targetNodeId": str(node),
                    "principalId": str(uuid4()),
                    "grantId": str(uuid4()),
                    "grantRevision": 1,
                    "revocationGeneration": 1,
                    "grantSha256": "22" * 32,
                    "permission": "apps.launch",
                    "issuedAt": now.isoformat(),
                    "expiresAt": (now + timedelta(seconds=25)).isoformat(),
                },
            }
            apps.start(value)
            sessions.append(value["sessionId"])
        wait(lambda: all((project / (label + "-uid")).is_file() for label in ("one", "two")))
        assert all(
            (project / (label + "-uid")).read_text() == str(worker.pw_uid)
            for label in ("one", "two")
        )
        pids = [apps.status(value)["pid"] for value in sessions]
        assert all(pids)
        protocol, windows, receive, send = connect()
        selected_window = windows["Potbot native CI one"]

        def type_key():
            send(["focus", selected_window, []])
            for pressed in (True, False):
                send(["key-action", selected_window, "a", pressed, [], 97, "a", 38, 0])
            drive(0.25)
            receive()

        type_key()
        assert (project / "one-keys").read_text() == ""
        send(["window-close", selected_window])
        send(["window-signal", selected_window, "SIGTERM"])
        send(["shutdown-server"])
        drive(0.3)
        assert [apps.status(value)["pid"] for value in sessions] == pids
        snapshot = display.snapshot()
        issued = datetime.now(UTC)
        display.install_input(
            {
                "profile": native_xpra_guard.INPUT_PROFILE,
                "workspaceId": str(workspace),
                "nodeId": str(node),
                "guiEpoch": snapshot["guiEpoch"],
                "configurationSha256": profile.sha256,
                "kernelBootId": display.boot,
                "streamId": str(uuid4()),
                "principalId": str(uuid4()),
                "grantId": str(uuid4()),
                "grantRevision": 1,
                "grantSha256": "33" * 32,
                "permission": "apps.input",
                "issuedAt": issued.isoformat(),
                "expiresAt": (issued + timedelta(seconds=2)).isoformat(),
            }
        )
        drive(0.1)
        type_key()
        wait(lambda: (project / "one-keys").read_text() == "a", seconds=3)
        send(["window-close", selected_window])
        send(["window-signal", selected_window, "SIGTERM"])
        drive(2.1)
        type_key()
        assert (project / "one-keys").read_text() == "a"
        assert [apps.status(value)["pid"] for value in sessions] == pids
        protocol.close()
        protocol = None
        drive(0.3)
        protocol, windows, receive, send = connect()
        assert len(windows) == 2 and [apps.status(value)["pid"] for value in sessions] == pids
        protocol.close()
        protocol = None
        drive(0.3)
        qt_acceptance(display, project, args.output.parent / "native-xpra-client")
        if args.native_syn_python is not None:
            with native_transport(args.native_syn_python, display, root) as native:
                qt_acceptance(
                    display, project, args.output.parent / "native-xpra-syn-client", native
                )
        assert [apps.status(value)["pid"] for value in sessions] == pids
        assert apps.stop(sessions[0])["state"] == "closed"
        assert apps.status(sessions[1])["pid"] == pids[1]
        command("/usr/bin/systemctl", "stop", unit)
        wait(lambda: apps.status(sessions[1])["state"] == "closed")
        receipt = {
            "result": "passed",
            "xpra_version": xpra.__version__,
            "actual_Xorg_dummy": True,
            "real_Xpra_protocol": True,
            "real_window_draw_packets": 2,
            "workspace_uid": worker.pw_uid,
            "separate_gui_uid": gui_user.pw_uid,
            "view_cannot_type_close_signal_or_shutdown": True,
            "leased_input_and_expiry": True,
            "detach_reconnect_preserves_original_pids": True,
            "separate_stop_and_gui_unit_fence": True,
            "actual_Qt_HTML5_decode": True,
            "native_Syn_stream": args.native_syn_python is not None,
            "physical_hosts": False,
            "performance_qualified": False,
            "grant_replication": "synthetic Home profile admission and direct control grant",
            "blogworthiness": "FAIL: routine isolated acceptance; feature story retained by implementation owner",
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(receipt, sort_keys=True))
    except BaseException:
        print(
            subprocess.run(
                ["/usr/bin/journalctl", "--no-pager", "-n", "80", "-u", unit],
                capture_output=True,
                text=True,
            ).stdout
        )
        for log in sorted((gui_home / ".potbot/x11").glob("xpra*.log"))[-3:]:
            if log.is_file() and not log.is_symlink():
                print(log.read_text(encoding="utf-8")[-18000:])
        raise
    finally:
        if protocol is not None:
            protocol.close()
        if display is not None:
            display.clear_input()
        for value in sessions:
            subprocess.run(
                ["/usr/bin/systemctl", "stop", "potbot-ra-" + value.replace("-", "") + ".service"],
                capture_output=True,
                timeout=15,
            )
        subprocess.run(["/usr/bin/systemctl", "stop", unit], capture_output=True, timeout=15)
        assignment.close()
        for user in reversed(accounts):
            assert (
                subprocess.run(
                    ["/usr/bin/pgrep", "-u", str(user.pw_uid)], capture_output=True
                ).returncode
                == 1
            )
            command("/usr/sbin/userdel", user.pw_name)
            runtime = Path("/tmp/potbot-xpra-u" + str(user.pw_uid))
            if runtime.exists():
                assert runtime.parent == Path("/tmp") and runtime.name == "potbot-xpra-u" + str(
                    user.pw_uid
                )
                shutil.rmtree(runtime)
        if display is not None and display.profile.control_root.exists():
            assert display.profile.control_root.parent == Path("/var/lib/potbot-native-gui-control")
            shutil.rmtree(display.profile.control_root)
        assert root.parent == Path("/var/lib") and root.name.startswith("potbot-xpra-ci-")
        shutil.rmtree(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
