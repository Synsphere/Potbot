#!/usr/bin/env python3
"""Disposable Xpra + signed-rootfs native Chromium startup fixture.

No real sign-in, external CONNECT, cookies, or browser instrumentation. The
fixture gateway denies all destinations; success means only an observed
native process/window inside the dedicated private Xpra display.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from potbot.tools.isolation import _seccomp_fd
from potbot.tools.native_owner_browser import network_namespace_identity

ROOT = Path(__file__).resolve().parents[1]


def terminate(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def all_renderer_checks(
    bases: list[tuple[int, dict[str, str], tuple[int, ...]]],
    renderers: list[tuple[int, dict[str, str], tuple[int, ...]]],
) -> tuple[bool, bool, bool]:
    """Require one unambiguous browser baseline and every observed renderer."""
    if len(bases) != 1 or not renderers:
        return False, False, False
    base_filters, base_status, base_ns = bases[0]
    if len(base_ns) != 3 or base_filters <= 0 or base_status.get("Seccomp") != "2":
        return False, False, False
    nested = all(
        len(ns) == 3 and all(a != b for a, b in zip(base_ns, ns, strict=True))
        for _, _, ns in renderers
    )
    extra = all(
        filters > base_filters and status.get("Seccomp") == "2" and status.get("NoNewPrivs") == "1"
        for filters, status, _ in renderers
    )
    try:
        zero_caps = all(int(status.get("CapEff", "1"), 16) == 0 for _, status, _ in renderers)
    except ValueError:
        zero_caps = False
    return nested, extra, zero_caps


def fixture_sandbox_evidence(root_pid: int) -> dict[str, bool]:
    """Read kernel metadata of only descendants of this synthetic fixture."""
    parents: dict[int, int] = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            tail = (path / "stat").read_text().rsplit(")", 1)[1].split()
            parents[int(path.name)] = int(tail[1])
        except (OSError, ValueError, IndexError):
            continue
    descendants = {root_pid}
    for _ in range(len(parents)):
        update = {pid for pid, parent in parents.items() if parent in descendants} - descendants
        if not update:
            break
        descendants.update(update)
    bases = []
    renderers = []
    native_flags = True
    browser_seen = False
    renderer_seen = False
    zygote_seen = False
    gpu_seen = False
    metadata_unavailable = False
    for pid in descendants:
        proc = Path("/proc") / str(pid)
        try:
            command = (proc / "cmdline").read_bytes()[:8192].split(b"\0")
            if not command or Path(os.fsdecode(command[0])).name not in {"chromium", "chrome"}:
                continue
            if any(
                flag in command
                for flag in (
                    b"--no-sandbox",
                    b"--disable-namespace-sandbox",
                    b"--disable-seccomp-filter-sandbox",
                )
            ):
                native_flags = False
            zygote_seen |= b"--type=zygote" in command
            gpu_seen |= b"--type=gpu-process" in command
            if b"--type=renderer" in command:
                renderer_seen = True
            elif not any(arg.startswith(b"--type=") for arg in command):
                browser_seen = True
            status = {
                line.partition(":")[0]: line.partition(":")[2].strip()
                for line in (proc / "status").read_text().splitlines()
                if ":" in line
            }
            namespaces = tuple(
                (proc / "ns" / part).stat().st_ino for part in ("user", "pid", "net")
            )
            record = (int(status.get("Seccomp_filters", "0")), status, namespaces)
            if b"--type=renderer" in command:
                renderers.append(record)
            elif not any(arg.startswith(b"--type=") for arg in command):
                bases.append(record)
        except (OSError, ValueError):
            metadata_unavailable = True
            continue
    nested, extra_filter, zero_caps = all_renderer_checks(bases, renderers)
    return {
        "browser_process_observed": browser_seen,
        "renderer_process_observed": renderer_seen,
        "zygote_process_observed": zygote_seen,
        "gpu_process_observed": gpu_seen,
        "renderer_kernel_metadata_unavailable": metadata_unavailable
        or (renderer_seen and not renderers),
        "no_browser_sandbox_disable_flags": native_flags,
        "renderer_nested_user_pid_net": nested,
        "renderer_additional_seccomp_filter": extra_filter,
        "renderer_zero_effective_caps": zero_caps,
        "native_browser_sandbox_verified": (
            native_flags and not metadata_unavailable and nested and extra_filter and zero_caps
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument("--diagnose-startup", action="store_true")
    parser.add_argument("--private-session-bus", action="store_true")
    parser.add_argument("--native-nesting", action="store_true")
    parser.add_argument("--sandbox-status-output", type=Path)
    args = parser.parse_args()
    if args.private_session_bus and not args.diagnose_startup:
        parser.error("private session-bus comparison requires the diagnostic fixture")
    if args.sandbox_status_output is not None and (
        args.diagnose_startup
        or args.sandbox_status_output.exists()
        or not args.sandbox_status_output.parent.is_dir()
    ):
        parser.error("sandbox-status capture requires a new file and no other diagnostic mode")
    rootfs = args.rootfs.resolve(strict=True)
    for relative in ("usr/bin/chromium", "opt/potbot/browser/bin/python"):
        assert (rootfs / relative).is_file(), relative
    host_device, host_inode = network_namespace_identity()

    with tempfile.TemporaryDirectory(prefix="potbot-owner-xpra-fixture-") as name:
        fixture = Path(name)
        display = next(
            n
            for n in range(220, 300)
            if not Path(f"/tmp/.X11-unix/X{n}").exists() and not Path(f"/tmp/.X{n}-lock").exists()
        )
        auth = fixture / "Xauthority"
        auth.touch(mode=0o600)
        runtime = fixture / "runtime"
        sockets = fixture / "sockets"
        code = fixture / "code"
        for directory in (runtime, sockets, code):
            directory.mkdir(mode=0o700)
        for relative in (
            "tools/native_owner_browser.py",
            "tools/connect_policy.py",
            "domain/errors.py",
        ):
            dest = code / "potbot" / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "src/potbot" / relative, dest)
        shutil.copyfile(
            ROOT / "src/potbot/tools/native_owner_browser_worker.py", code / "worker.py"
        )
        if args.diagnose_startup:
            # Test-only interception of process stderr, not any browser request.
            # The fixture has no external routes or real account material. The
            # raw bytes never leave the ephemeral private filesystem.
            (code / "diagnostic.py").write_text(
                """import json, subprocess, pathlib, threading, time, worker
original = subprocess.Popen
path = pathlib.Path('/home/.tmp/synthetic-browser-stderr')
def launch(*args, **kwargs):
    if args and args[0][0] == '/usr/bin/chromium':
        if PRIVATE_BUS:
            args=(('/usr/bin/dbus-run-session','--',*args[0]),*args[1:])
        with path.open('wb') as out:
            kwargs['stderr'] = out
            return original(*args, **kwargs)
    return original(*args, **kwargs)
worker.subprocess.Popen = launch
patterns = {
    'fixture_chromium_native_sandbox_unavailable': (
        b'No usable sandbox', b'Failed to move to new namespace', b'namespace sandbox'),
    'fixture_chromium_operation_denied': (b'Operation not permitted',),
    'fixture_chromium_root_uid': (b'Running as root',),
    'fixture_chromium_display_unavailable': (b'Missing X server', b'cannot open display'),
    'fixture_chromium_permission_denied': (b'Permission denied',),
    'fixture_chromium_zygote_error': (b'zygote_host_impl', b'zygote_communication'),
    'fixture_chromium_dbus_error': (b'Failed to connect to the bus',),
    'fixture_private_bus_start_error': (b'dbus-run-session:',b'Failed to start message bus'),
    'fixture_private_bus_bind_error': (b'Failed to bind socket',b'Failed to listen on socket'),
    'fixture_private_bus_readonly_error': (b'Read-only file system',),
    'fixture_private_bus_missing_path': (b'No such file or directory',),
    'fixture_chromium_shared_memory_error': (b'Failed to create shared memory',),
}
seen = set()
def report():
    try:
        with path.open('rb') as source:
            raw = source.read(65536)
    except OSError:
        return
    for phase, needles in patterns.items():
        if phase not in seen and any(needle in raw for needle in needles):
            seen.add(phase)
            print(json.dumps({'phase':phase}),flush=True)
def watch():
    for index in range(90):
        report()
        if index == 20 and not seen:
            print(json.dumps({'phase':'fixture_chromium_no_classified_error'}),flush=True)
        time.sleep(1)
threading.Thread(target=watch, daemon=True).start()
status = worker.main()
report()
raise SystemExit(status)
""".replace("PRIVATE_BUS", repr(args.private_session_bus)),
                encoding="utf8",
            )
        if args.sandbox_status_output is not None:
            # Only an internal diagnostic page in an empty synthetic fixture.
            # The production worker and owner UI never accept chrome:// URLs
            # through the sign-in envelope or expose any debugging interface.
            (code / "sandbox_status.py").write_text(
                """import subprocess, worker
original = subprocess.Popen
def launch(*args, **kwargs):
    if args and args[0][0]=='/usr/bin/chromium':
        args=((*args[0][:-1], 'chrome://sandbox/'),*args[1:])
    return original(*args, **kwargs)
worker.subprocess.Popen=launch
raise SystemExit(worker.main())
""",
                encoding="utf8",
            )
        # Only synthetic static source is transferred into the test mount.
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(fixture),
            "DISPLAY": f":{display}",
            "XAUTHORITY": str(auth),
            "XDG_RUNTIME_DIR": str(runtime),
            "LANG": "C.UTF-8",
        }
        x_socket = Path(f"/tmp/.X11-unix/X{display}")
        xpra = None
        browser = None
        gateway_thread = None
        stop = threading.Event()
        gateway_path = fixture / "fixture.sock"
        gateway = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        gateway.bind(str(gateway_path))
        os.chmod(gateway_path, 0o600)
        gateway.listen(4)
        gateway.settimeout(0.25)

        def deny_gateway() -> None:
            while not stop.is_set():
                try:
                    peer, _ = gateway.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                with peer:
                    peer.settimeout(1)
                    try:
                        peer.recv(4096)
                        peer.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    except OSError:
                        pass

        try:
            gateway_thread = threading.Thread(target=deny_gateway, daemon=True)
            gateway_thread.start()
            with (fixture / "xpra.log").open("wb") as log:
                xpra = subprocess.Popen(
                    [
                        "xpra",
                        "seamless",
                        f":{display}",
                        "--backend=x11",
                        "--use-display=no",
                        "--daemon=no",
                        "--attach=no",
                        "--exit-with-client=no",
                        "--start-new-commands=no",
                        "--systemd-run=no",
                        "--mdns=no",
                        "--readonly=yes",
                        "--clipboard=no",
                        "--printing=no",
                        "--file-transfer=no",
                        "--speaker=off",
                        "--microphone=off",
                        "--webcam=no",
                        "--html=off",
                        f"--socket-dir={sockets}",
                        f"--bind={sockets / 'protocol.sock'}",
                    ],
                    env=env,
                    cwd=fixture,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                )
                for _ in range(80):
                    if xpra.poll() is not None:
                        raise RuntimeError("fixture Xpra exited")
                    if x_socket.is_socket() and auth.stat().st_size:
                        break
                    time.sleep(0.25)
                else:
                    raise RuntimeError("fixture Xpra did not start")
                # Synchronize only the fixture's ephemeral authority with the
                # new UTS namespace, never existing Potbot/browser credentials.
                result = subprocess.run(
                    ["xauth", "-f", str(auth), "nlist", f":{display}"],
                    env=env,
                    capture_output=True,
                    check=True,
                    timeout=5,
                )
                line = next(line for line in result.stdout.splitlines() if line.strip())
                subprocess.run(
                    ["xauth", "-f", str(auth), "nmerge", "-"],
                    input=b"ffff" + line[4:] + b"\n",
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=5,
                )
                fd = _seccomp_fd(
                    private_owner_browser_ipc=True,
                    private_owner_chromium_nested=args.native_nesting,
                )
                try:
                    browser = subprocess.Popen(
                        [
                            "/usr/bin/bwrap",
                            "--unshare-all",
                            "--die-with-parent",
                            "--cap-drop",
                            "ALL",
                            "--uid",
                            "1000",
                            "--gid",
                            "1000",
                            "--ro-bind",
                            str(rootfs),
                            "/",
                            "--proc",
                            "/proc",
                            "--dev",
                            "/dev",
                            "--tmpfs",
                            "/home",
                            "--dir",
                            "/home/.tmp",
                            "--dir",
                            "/home/.tmp/.X11-unix",
                            "--ro-bind",
                            str(x_socket),
                            f"/home/.tmp/.X11-unix/X{display}",
                            "--ro-bind",
                            str(auth),
                            "/home/.tmp/potbot-agent-Xauthority",
                            "--dir",
                            "/home/.tmp/.potbot-connect",
                            "--ro-bind",
                            str(gateway_path),
                            "/home/.tmp/.potbot-connect/egress.sock",
                            "--ro-bind",
                            str(code),
                            "/home/.tmp/.fixture",
                            "--clearenv",
                            "--setenv",
                            "DISPLAY",
                            f":{display}",
                            "--setenv",
                            "XAUTHORITY",
                            "/home/.tmp/potbot-agent-Xauthority",
                            "--setenv",
                            "HOME",
                            "/home/.tmp",
                            "--setenv",
                            "PATH",
                            "/usr/bin:/bin",
                            "--chdir",
                            "/home/.tmp",
                            "--seccomp",
                            str(fd),
                            "--",
                            "/opt/potbot/browser/bin/python",
                            "/home/.tmp/.fixture/diagnostic.py"
                            if args.diagnose_startup
                            else "/home/.tmp/.fixture/sandbox_status.py"
                            if args.sandbox_status_output is not None
                            else "/home/.tmp/.fixture/worker.py",
                        ],
                        pass_fds=(fd,),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                finally:
                    os.close(fd)
                assert browser.stdin is not None
                browser.stdin.write(
                    (
                        json.dumps(
                            {
                                "mode": "owner-native-connect-v1",
                                "ownerOnly": True,
                                "sessionId": uuid4().hex,
                                "primaryHost": "fixture.example",
                                "hosts": ["fixture.example"],
                                "expiresUnix": time.time() + 120,
                                "parentNetDevice": host_device,
                                "parentNetInode": host_inode,
                                "gatewayToken": secrets.token_urlsafe(32),
                                "url": "https://fixture.example/",
                            }
                        )
                        + "\n"
                    ).encode()
                )
                browser.stdin.close()
                # Do not terminate just because a window appears: Chromium
                # can draw before the worker's separate startup receipt.
                window = False
                window_id = None
                assertion = {"native_browser_sandbox_verified": False}
                raw = bytearray()
                assert browser.stdout is not None
                receipt_line = b'{"phase":"native_browser_process_started"}\n'
                deadline = time.monotonic() + (
                    30 if args.diagnose_startup or args.sandbox_status_output else 75
                )
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([browser.stdout.fileno()], [], [], 0)
                    if ready and len(raw) < 4096:
                        raw.extend(os.read(browser.stdout.fileno(), 4096 - len(raw)))
                    if browser.poll() is not None:
                        break
                    if not window:
                        listing = subprocess.run(
                            ["xwininfo", "-root", "-tree"],
                            env=env,
                            capture_output=True,
                            timeout=3,
                            check=False,
                        )
                        matched = re.search(
                            rb"(?m)^\s*(0x[0-9a-fA-F]+)\s+[^\n]*Chromium", listing.stdout
                        )
                        if matched:
                            window_id = int(matched.group(1), 16)
                            window = True
                    if window and receipt_line in raw:
                        assertion = fixture_sandbox_evidence(browser.pid)
                        if assertion["native_browser_sandbox_verified"]:
                            break
                    time.sleep(0.25)
                status_captured = False
                if (
                    args.sandbox_status_output is not None
                    and window_id is not None
                    and receipt_line in raw
                ):
                    # Xpra screenshots only this disposable, owner-less fixture
                    # display. Never run this against a private sign-in window.
                    screenshot = fixture / "sandbox-status.png"
                    time.sleep(1)
                    result = subprocess.run(
                        [
                            "/usr/bin/python3",
                            "-c",
                            (
                                "import gi,sys;"
                                "gi.require_version('Gdk','3.0');"
                                "gi.require_version('GdkX11','3.0');"
                                "from gi.repository import Gdk,GdkX11;"
                                "assert Gdk.init_check([])[0];"
                                "display=Gdk.Display.get_default();"
                                "window=GdkX11.X11Window.foreign_new_for_display(display,int(sys.argv[2]));"
                                "assert window is not None;"
                                "w,h=window.get_width(),window.get_height();"
                                "assert 0<w<=4096 and 0<h<=4096;"
                                "pix=Gdk.pixbuf_get_from_window(window,0,0,w,h);"
                                "assert pix is not None;"
                                "pix.savev(sys.argv[1],'png',[],[])"
                            ),
                            str(screenshot),
                            str(window_id),
                        ],
                        # Explicit disposable fixture Xauthority and DISPLAY;
                        # GDK reads the matched disposable Chromium window, not a live
                        # Xpra stream or application screenshot API.
                        env={**env, "GDK_BACKEND": "x11"},
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        check=False,
                    )
                    if (
                        result.returncode == 0
                        and screenshot.is_file()
                        and screenshot.stat().st_size <= 8 * 1024 * 1024
                    ):
                        data = screenshot.read_bytes()
                        if data.startswith(b"\x89PNG\r\n\x1a\n"):
                            with args.sandbox_status_output.open("xb") as out:
                                out.write(data)
                            status_captured = True
                intentional_stop = browser.poll() is None
                if intentional_stop:
                    terminate(browser)
                raw.extend(browser.stdout.read(max(0, 4096 - len(raw))))
                # Only fixed worker phase rows are retained. No arbitrary
                # browser process output is ever published.
                phases = []
                for line in raw.splitlines():
                    try:
                        value = json.loads(line)
                        if set(value) == {"phase"} and value["phase"] in {
                            "native_browser_process_started",
                            "native_browser_process_closed",
                            "native_browser_launch_rejected",
                            "fixture_chromium_native_sandbox_unavailable",
                            "fixture_chromium_operation_denied",
                            "fixture_chromium_root_uid",
                            "fixture_chromium_display_unavailable",
                            "fixture_chromium_permission_denied",
                            "fixture_chromium_other_exit",
                            "fixture_chromium_zygote_error",
                            "fixture_chromium_dbus_error",
                            "fixture_private_bus_start_error",
                            "fixture_private_bus_bind_error",
                            "fixture_private_bus_readonly_error",
                            "fixture_private_bus_missing_path",
                            "fixture_chromium_shared_memory_error",
                            "fixture_chromium_no_classified_error",
                        }:
                            phases.append(value["phase"])
                    except (TypeError, ValueError):
                        continue
                print(
                    json.dumps(
                        {
                            "fixture_xpra": True,
                            "diagnostic_only": args.diagnose_startup,
                            "private_session_bus_fixture_only": args.private_session_bus,
                            "sandbox_status_fixture_only": args.sandbox_status_output is not None,
                            "sandbox_status_captured": status_captured,
                            "native_nesting": args.native_nesting,
                            "native_process_started": "native_browser_process_started" in phases,
                            "native_window_observed": window,
                            **assertion,
                            "fixture_intentional_stop": intentional_stop,
                            "worker_phases": phases,
                            "worker_exit_status": browser.returncode,
                            "external_requests": 0,
                            "oauth_qualified": False,
                        },
                        sort_keys=True,
                    )
                )
                return (
                    0
                    if window
                    and "native_browser_process_started" in phases
                    and assertion["native_browser_sandbox_verified"]
                    and not args.diagnose_startup
                    and args.sandbox_status_output is None
                    else 1
                )
        finally:
            terminate(browser)
            terminate(xpra)
            stop.set()
            gateway.close()
            if gateway_thread is not None:
                gateway_thread.join(timeout=3)


if __name__ == "__main__":
    raise SystemExit(main())
