"""Separate non-root display service composing the maintained Xpra lifecycle."""

from __future__ import annotations

import argparse
import os
import signal
import socket
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.tools.native_gui import STATUS, NativeGuiProfile
from potbot.tools.native_remote_services import canonical, protected
from potbot.tools.xpra_seamless import XpraSeamlessSession, XpraSessionError


class GuardedSession(XpraSeamlessSession):
    def __init__(self, *args: Any, profile: NativeGuiProfile, epoch: str, **kwargs: Any) -> None:
        self.native_profile, self.gui_epoch = profile, epoch
        super().__init__(*args, **kwargs)

    def start(self) -> None:
        deadline = time.monotonic() + self.startup_timeout
        super().start()
        try:
            # Xpra binds its pathname before it calls listen(). Publishing a
            # status at bind time races the first viewer. One startup probe
            # confirms this private socket accepts before status can be saved.
            while time.monotonic() < deadline:
                if not self.running:
                    raise XpraSessionError("Native Xpra exited before accepting its viewer")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(0.1)
                    try:
                        probe.connect(str(self.protocol_socket))
                    except (ConnectionRefusedError, FileNotFoundError, TimeoutError):
                        time.sleep(0.05)
                        continue
                return
            raise XpraSessionError("Native Xpra protocol listener startup timed out")
        except Exception:
            self.stop()
            raise

    def _verify_no_tcp_listener(self) -> None:
        super()._verify_no_tcp_listener()
        if self._process is None:
            raise ValueError("The native graphical server is absent")
        measured = False
        for candidate in Path("/proc").iterdir():
            if not candidate.name.isdecimal():
                continue
            try:
                # Xpra starts Xorg in a separate session/process group. The
                # owned server remains its direct parent (pinned vfb_util.py).
                status = (candidate / "status").read_text(encoding="ascii")
                parent = next(
                    row.split()[1] for row in status.splitlines() if row.startswith("PPid:")
                )
                if int(parent) != self._process.pid:
                    continue
                executable = (candidate / "exe").resolve(strict=True)
                if executable.name == "Xvfb":
                    raise ValueError("Native GUI requires Xorg/Xdummy; Xvfb is not qualified")
                if executable.name != "Xorg":
                    continue
                protected(executable, maximum=128 * 1024**2)
                maps = (candidate / "maps").read_text(encoding="utf-8").splitlines()
                drivers = {
                    row.split()[-1] for row in maps if row.split()[-1].endswith("/dummy_drv.so")
                }
                if len(drivers) != 1:
                    raise ValueError("The actual native Xorg dummy driver is absent")
                protected(Path(drivers.pop()), maximum=16 * 1024**2)
                measured = True
            except (ProcessLookupError, FileNotFoundError):
                continue
        if not measured:
            raise ValueError("The actual native Xorg/Xdummy backend was not observed")

    def command(self) -> tuple[str, ...]:
        profile = self.native_profile
        return (
            self.binary,
            "-I",
            "-B",
            profile.value["guard_entrypoint"],
            "--input-state",
            str(profile.input_state),
            "--workspace-id",
            profile.value["workspace_id"],
            "--node-id",
            profile.value["node_id"],
            "--gui-epoch",
            self.gui_epoch,
            "--configuration-sha256",
            profile.sha256,
            "--",
            *super().command()[1:],
            "--control=no",
            "--commands=no",
            "--dbus=no",
            "--notifications=no",
            "--mmap=no",
            "--ssh=no",
            "--shell=no",
            "--dbus-control=no",
            "--xvfb=Xdummy",
            "--socket-permissions=600",
        )


def run(profile: NativeGuiProfile, stopped: Any) -> None:
    from potbot.tools.x11_workspace_server import WorkspaceXServer

    profile.installation()
    value = profile.value
    if (os.getuid(), os.getgid()) != (value["uid"], value["gid"]):
        raise ValueError("Native display service has the wrong account")
    epoch = str(uuid4())
    boot = str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))

    def factory(*args: Any, **kwargs: Any) -> GuardedSession:
        return GuardedSession(*args, profile=profile, epoch=epoch, **kwargs)

    server = WorkspaceXServer(
        UUID(value["workspace_id"]),
        Path(value["home"]),
        xpra_executable=value["system_python"],
        readonly_mode=True,
        session_factory=factory,
    )
    status = profile.status_file
    # An existing service owns its status. No process-ID guessing or blind
    # overwrite can turn a previous display into a new session.
    if status.exists() or status.is_symlink():
        raise ValueError("Native display status needs original-owner reconciliation")
    own_status = False
    try:
        server.start()
        while not stopped.is_set():
            server.environment()
            selected = {
                "profile": STATUS,
                "configurationSha256": profile.sha256,
                "workspaceId": value["workspace_id"],
                "nodeId": value["node_id"],
                "guiEpoch": epoch,
                "kernelBootId": boot,
                "pid": os.getpid(),
                "display": server.display,
                "socket": str(server.xpra_protocol_socket),
                "observedAt": datetime.now(UTC).isoformat(),
            }
            temporary = status.with_name(".native-gui-status-" + epoch)
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(canonical(selected))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, status)
                own_status = True
            finally:
                temporary.unlink(missing_ok=True)
            stopped.wait(0.25)
    finally:
        if own_status:
            status.unlink(missing_ok=True)
        server.stop()


def main(argv: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--profile-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        profile = NativeGuiProfile.read(args.profile, args.profile_sha256)
        stopped = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stopped.set())
        run(profile, stopped)
        return 0
    except Exception:
        print('{"error":"native_gui_unavailable_reconciliation_required"}', flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
