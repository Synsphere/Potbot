"""Opt-in real Xpra/Chromium fixture inside an operator-selected read-only rootfs.

This is a disposable benchmark owner, not an installed operator or native Syn
qualification. No Xvfb or unconfined-browser fallback exists.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    if os.environ.get("POTBOT_RUN_APP_BENCHMARK") != "1":
        raise SystemExit("Set POTBOT_RUN_APP_BENCHMARK=1 for isolated real app acceptance")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--display", default=":688")
    args = parser.parse_args()
    rootfs = args.rootfs.resolve(strict=True)
    workspace = args.workspace.resolve(strict=True)
    if not (rootfs / "opt/potbot/browser/bin/python").is_file():
        raise SystemExit("Selected rootfs lacks the installed browser runtime")
    from potbot.tools.xpra_browser_control import BrowserControlChannel
    from potbot.tools.xpra_seamless import XpraSeamlessSession

    private = workspace / ".potbot" / "x11"
    private.mkdir(parents=True, mode=0o700, exist_ok=False)
    authority = private / "Xauthority"
    authority.touch(mode=0o600, exist_ok=False)
    subprocess.run(
        ["xauth", "-f", str(authority), "add", args.display, ".", secrets.token_hex(16)],
        check=True,
        capture_output=True,
    )
    x11 = private / "sockets"
    x11.mkdir(mode=0o1777)
    wrapper = private / "xpra-private-socket"
    runtime = "/tmp/potbot-xpra-u" + str(os.getuid())
    wrapper.write_text(
        "#!/bin/sh\nexec /usr/bin/bwrap --die-with-parent --unshare-pid --bind / / --tmpfs /tmp --bind "
        + shlex.quote(runtime)
        + " "
        + shlex.quote(runtime)
        + " --bind "
        + shlex.quote(str(x11))
        + ' /tmp/.X11-unix /usr/bin/xpra "$@"\n'
    )
    wrapper.chmod(0o700)

    class FixtureDisplay(XpraSeamlessSession):
        @property
        def x_socket(self):
            return x11 / ("X" + self.display[1:])

        def command(self):
            # Require the actual Xorg dummy driver. Xpra's host default is Xvfb.
            xorg = (
                "/usr/lib/xorg/Xorg -noreset -nolisten tcp -novtswitch -sharevts -config /etc/xpra/xorg.conf -auth "
                + str(authority)
            )
            return (*super().command(), "--socket-dirs=" + str(self.socket_dir), "--xvfb=" + xorg)

    display = FixtureDisplay(workspace, args.display, authority, binary=str(wrapper))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    process = None
    native_process = None
    native_log = None
    try:
        display.start()
        (workspace / ".tmp").mkdir(mode=0o700, exist_ok=True)
        argv = [
            "bwrap",
            "--die-with-parent",
            "--unshare-all",
            "--new-session",
            "--ro-bind",
            str(rootfs),
            "/",
            "--bind",
            str(workspace),
            "/home",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--dir",
            "/home/.tmp/.X11-unix",
            "--bind",
            str(display.x_socket),
            "/home/.tmp/.X11-unix/X" + args.display[1:],
            "--ro-bind",
            str(authority),
            "/home/.tmp/Xauthority",
            "--ro-bind",
            str(ROOT / "src"),
            "/home/.potbot-source",
            "--setenv",
            "DISPLAY",
            args.display,
            "--setenv",
            "XAUTHORITY",
            "/home/.tmp/Xauthority",
            "--setenv",
            "HOME",
            "/home",
            "--setenv",
            "PYTHONPATH",
            "/home/.potbot-source",
            "--chdir",
            "/home",
            "/opt/potbot/browser/bin/python",
            "-m",
            "potbot.tools.xpra_browser_worker",
            "--engine",
            "playwright",
        ]
        with (private / "browser.log").open("wb") as log:
            process = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
            )
            channel = BrowserControlChannel(process)
            channels = [channel]
            channel.confirm_startup(timeout=27.0)
            initial = channel.call({"op": "state"})
            print(
                json.dumps(
                    {
                        "ready": True,
                        "runtime": initial,
                        "rootfs": str(rootfs),
                        "qualification": "disposable Xpra/Bubblewrap fixture; native Syn/operator qualification is separate",
                    }
                ),
                flush=True,
            )
            for line in sys.stdin:
                if len(line) > 8192:
                    raise ValueError("Benchmark bridge request exceeds bound")
                command = json.loads(line)
                if command == {"op": "close"}:
                    break
                if command == {"op": "native.start"}:
                    if native_process is not None:
                        raise ValueError("Native fixture is already running")
                    native_log = (private / "native.log").open("wb")
                    native_process = subprocess.Popen(
                        [*argv[:-4], "/home/native_window.py"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=native_log,
                    )
                    channel = BrowserControlChannel(native_process, startup_required=False)
                    channels.append(channel)
                    print(
                        json.dumps({"ok": True, "result": channel.call({"op": "state"})}),
                        flush=True,
                    )
                    continue
                try:
                    result = channel.call(command)
                    print(json.dumps({"ok": True, "result": result}), flush=True)
                except Exception as error:
                    print(json.dumps({"ok": False, "error": type(error).__name__}), flush=True)
            for channel in channels:
                channel.close()
        return 0
    finally:
        for owned in (process, native_process):
            if owned is not None:
                if owned.stdin and not owned.stdin.closed:
                    owned.stdin.close()
                try:
                    owned.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    owned.terminate()
                    owned.wait(timeout=5)
        if native_log is not None:
            native_log.close()
        display.stop()


if __name__ == "__main__":
    raise SystemExit(main())
