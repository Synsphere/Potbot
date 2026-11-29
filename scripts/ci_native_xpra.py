"""Disposable real Xpra/Xorg/input/cgroup acceptance, with no Syn or Qt claim."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import queue
import shutil
import socket
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4


def command(*argv):
    return subprocess.run(argv, check=True, capture_output=True, timeout=30).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert os.getuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("POTBOT_NATIVE_REMOTE_CI") == "1"
    import xpra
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
        packets = queue.Queue(maxsize=256)
        selected_protocol = SocketProtocol(
            connection, lambda _protocol, packet: packets.put(packet)
        )
        selected_protocol.enable_encoder("rencodeplus")
        selected_protocol.enable_compressor("none")
        selected_protocol.max_packet_size = 8 * 1024**2
        selected_protocol.start()
        selected_protocol.send_now(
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
                        selected_protocol.send_now(["map-window", *packet[1:6], {}])
                elif kind == "draw":
                    draws.add(int(packet[1]))
                    selected_protocol.send_now(
                        ["damage-sequence", packet[8], packet[1], packet[4], packet[5], 0]
                    )
                elif kind in {"disconnect", "connection-lost", "invalid", "gibberish"}:
                    raise AssertionError("The actual native Xpra protocol disconnected: " + kind)
            return len(windows) == 2 and all(value in draws for value in windows.values())

        wait(receive)
        return selected_protocol, windows, receive

    try:
        worker = create_account("potbot-w-" + workspace.hex[:16], project)
        gui_user = create_account("potbot-g-" + workspace.hex[:16], gui_home)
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
                "guard_entrypoint": str(Path(native_xpra_guard.__file__).resolve(strict=True)),
                "xpra_version": "6.5.6",
                "max_session_seconds": 120,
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
        executor = SystemdNativeExecutor(
            EffectJournal(root / "spool"),
            workspace_id=workspace,
            project_root=project,
            account=worker.pw_name,
            uid=worker.pw_uid,
            gid=worker.pw_gid,
            operations=operations,
            memory_capacity_bytes=256 * 1024**2,
            max_concurrent=2,
        )
        apps = NativeApplications(executor, display, max_session_seconds=120)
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
                    "sourceWorkspaceId": str(uuid4()),
                    "sourceNodeId": str(uuid4()),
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
        protocol, windows, receive = connect()
        selected_window = windows["Potbot native CI one"]

        def type_key():
            protocol.send_now(["focus", selected_window, []])
            for pressed in (True, False):
                protocol.send_now(["key-action", selected_window, "a", pressed, [], 97, "a", 38, 0])
            drive(0.25)
            receive()

        type_key()
        assert (project / "one-keys").read_text() == ""
        protocol.send_now(["window-close", selected_window])
        protocol.send_now(["window-signal", selected_window, "SIGTERM"])
        protocol.send_now(["shutdown-server"])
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
        protocol.send_now(["window-close", selected_window])
        protocol.send_now(["window-signal", selected_window, "SIGTERM"])
        drive(2.1)
        type_key()
        assert (project / "one-keys").read_text() == "a"
        assert [apps.status(value)["pid"] for value in sessions] == pids
        protocol.close()
        protocol = None
        drive(0.3)
        protocol, windows, receive = connect()
        assert len(windows) == 2 and [apps.status(value)["pid"] for value in sessions] == pids
        assert apps.stop(sessions[0])["state"] == "closed"
        assert apps.status(sessions[1])["pid"] == pids[1]
        protocol.close()
        protocol = None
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
            "actual_Qt_HTML5_decode": False,
            "native_Syn_stream": False,
            "physical_hosts": False,
            "performance_qualified": False,
            "grant_replication": "synthetic direct fixture",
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
