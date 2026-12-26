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
import secrets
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument("--diagnose-startup", action="store_true")
    args = parser.parse_args()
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
                """import json, subprocess, pathlib, worker
original = subprocess.Popen
path = pathlib.Path('/home/.tmp/synthetic-browser-stderr')
def launch(*args, **kwargs):
    if args and args[0][0] == '/usr/bin/chromium':
        with path.open('wb') as out:
            kwargs['stderr'] = out
            return original(*args, **kwargs)
    return original(*args, **kwargs)
worker.subprocess.Popen = launch
status = worker.main()
raw = path.read_bytes()[:65536] if path.exists() else b''
if b'No usable sandbox' in raw or b'Failed to move to new namespace' in raw or b'namespace sandbox' in raw:
    phase = 'fixture_chromium_native_sandbox_unavailable'
elif b'Operation not permitted' in raw:
    phase = 'fixture_chromium_operation_denied'
elif b'Running as root' in raw:
    phase = 'fixture_chromium_root_uid'
elif b'Missing X server' in raw or b'cannot open display' in raw:
    phase = 'fixture_chromium_display_unavailable'
elif b'Permission denied' in raw:
    phase = 'fixture_chromium_permission_denied'
else:
    phase = 'fixture_chromium_other_exit'
print(json.dumps({'phase':phase}),flush=True)
raise SystemExit(status)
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
                fd = _seccomp_fd(private_owner_browser_ipc=True)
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
                                "expiresUnix": time.time() + 60,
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
                # Native X window query only, on this empty fixture display.
                window = False
                for _ in range(60):
                    if browser.poll() is not None:
                        break
                    listing = subprocess.run(
                        ["xwininfo", "-root", "-tree"],
                        env=env,
                        capture_output=True,
                        timeout=3,
                        check=False,
                    )
                    if b"Chromium" in listing.stdout:
                        window = True
                        break
                    time.sleep(0.25)
                if browser.poll() is None:
                    terminate(browser)
                assert browser.stdout is not None
                raw = browser.stdout.read(4096)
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
                        }:
                            phases.append(value["phase"])
                    except (TypeError, ValueError):
                        continue
                print(
                    json.dumps(
                        {
                            "fixture_xpra": True,
                            "diagnostic_only": args.diagnose_startup,
                            "native_process_started": "native_browser_process_started" in phases,
                            "native_window_observed": window,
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
                    and not args.diagnose_startup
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
