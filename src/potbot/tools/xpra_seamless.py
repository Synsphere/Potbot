"""Xpra-only seamless workspace display: Xpra owns the virtual Xorg/Xdummy.

A separate Xvfb server is never started or managed. The host must provision
Xpra >= 6.3 with its Xdummy backend. Only the private Unix protocol socket
is exposed to our authenticated gateway; it is never mounted in the sandbox.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import signal
import socket
import stat
import struct
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from potbot.tools.connection_backoff import retry_before_dispatch, transient_connection_error

# Cold, audited Xorg startup can take over a minute on contended storage.
# The WSL bridge shares this budget and allows another 30s for its HTTP bind.
XPRA_STARTUP_TIMEOUT = 180.0


class XpraSessionError(RuntimeError):
    """Fail-closed Xpra lifecycle error. No display secrets in exception text."""


class XpraSeamlessSession:
    def __init__(
        self,
        root: Path,
        display: str,
        authority: Path,
        *,
        binary: str = "xpra",
        startup_timeout: float = XPRA_STARTUP_TIMEOUT,
        readonly_mode: bool = False,
        gui_audit_factory: Callable[[str, UUID], Any] | None = None,
    ) -> None:
        if not root.is_absolute() or not root.is_dir() or root.is_symlink():
            raise ValueError("Xpra requires an existing absolute workspace root")
        if (
            not display.startswith(":")
            or not display[1:].isdigit()
            or not 100 <= int(display[1:]) <= 999
        ):
            raise ValueError("Xpra requires a private display number")
        if not authority.is_absolute() or authority.is_symlink():
            raise ValueError("Xpra authority must be absolute and private")
        if not binary or ("/" in binary and not Path(binary).is_absolute()):
            raise ValueError("Xpra executable must be trusted")
        if not 2 <= startup_timeout <= XPRA_STARTUP_TIMEOUT:
            raise ValueError("Xpra startup timeout out of bounds")
        self.root, self.display, self.authority = root, display, authority
        if type(readonly_mode) is not bool:
            raise ValueError("readonly Xpra mode must be set by the operator")
        self.readonly_mode = readonly_mode
        self.binary, self.startup_timeout = binary, startup_timeout
        self.gui_audit_factory = gui_audit_factory
        self._gui_audit: Any = None
        self._gui_audit_faulted = False
        suffix = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
        self.host_runtime_root = Path(f"/tmp/potbot-xpra-u{os.getuid()}")
        private = self.host_runtime_root / suffix
        self.socket_dir = private / "sock"
        self.runtime_dir = private / "run"
        # Host Xpra output is never part of the guest's shared /home tree.
        # The operator provisions a private log root, normally /var/logs/ai/operator.
        self._log_custody = None
        if gui_audit_factory is not None:
            from potbot.tools.xpra_log_policy_s17 import XpraLogCustody

            self._log_custody = XpraLogCustody.from_environment(root)
            self.log_path = self._log_custody.live_path
        else:
            self.log_path = root / ".potbot" / "x11" / "xpra.log"
        self._process: subprocess.Popen[bytes] | None = None
        self._log: BinaryIO | None = None
        self._log_owned = False
        # Private socket identity previously observed from this object. Only a
        # cleanly stopped, inode-matching orphan can ever be reconciled on a
        # same-object restart; unrelated socket files remain a hard failure.
        self._last_owned_socket: tuple[Path, int, int] | None = None
        self._stopped_cleanly = False

    @property
    def running(self) -> bool:
        return (
            self._process is not None
            and self._process.poll() is None
            and (self._gui_audit is None or self._gui_audit.healthy)
            and (self._log_custody is None or self._log_custody.healthy)
        )

    @property
    def x_socket(self) -> Path:
        return Path(f"/tmp/.X11-unix/X{self.display[1:]}")

    def command(self) -> tuple[str, ...]:
        return (
            self.binary,
            "seamless",
            self.display,
            "--backend=x11",
            "--use-display=no",
            "--daemon=no",
            "--attach=no",
            "--exit-with-client=no",
            "--start-new-commands=no",
            "--systemd-run=no",
            "--mdns=no",
            *(("--readonly=yes",) if self.readonly_mode else ()),
            "--clipboard=no",
            "--printing=no",
            "--file-transfer=no",
            "--speaker=off",
            "--microphone=off",
            "--webcam=no",
            "--html=on",
            # The scoped broker deliberately discards caller environment. Xpra
            # applies these operator-selected values before creating its X server.
            f"--env=HOME={self.root}",
            f"--env=DISPLAY={self.display}",
            f"--env=XAUTHORITY={self.authority}",
            f"--env=XDG_RUNTIME_DIR={self.runtime_dir}",
            f"--socket-dir={self.socket_dir}",
            f"--bind={self.socket_dir / 'protocol.sock'}",
        )

    def _environment(self) -> dict[str, str]:
        allowed = ("PATH", "LANG", "LC_ALL", "TERM")
        clean = {k: os.environ[k] for k in allowed if k in os.environ}
        clean.update(
            {
                "HOME": str(self.root),
                "DISPLAY": self.display,
                "XAUTHORITY": str(self.authority),
                "XDG_RUNTIME_DIR": str(self.runtime_dir),
            }
        )
        return clean

    def socket_files(self) -> tuple[Path, ...]:
        if self.socket_dir.is_symlink() or not self.socket_dir.is_dir():
            return ()
        return tuple(
            p
            for p in self.socket_dir.iterdir()
            if not p.is_symlink() and stat.S_ISSOCK(p.lstat().st_mode)
        )

    @property
    def protocol_socket(self) -> Path:
        sockets = self.socket_files()
        if not self.running or len(sockets) != 1:
            raise XpraSessionError("Xpra protocol socket is unavailable or ambiguous")
        return sockets[0]

    def _display_authority_records(self) -> tuple[tuple[bytes, ...], tuple[bytes, ...] | None]:
        """Read only this operator-owned, display-scoped Xauthority file."""
        try:
            with os.fdopen(os.open(self.authority, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
                info = os.fstat(file.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or info.st_mode & 0o077
                ):
                    raise ValueError("unsafe authority file")
                raw = file.read(4097)
            if not raw or len(raw) > 4096:
                raise ValueError("invalid authority size")
            offset = 0
            records: dict[int, tuple[bytes, ...]] = {}
            while offset < len(raw):
                family = struct.unpack_from("!H", raw, offset)[0]
                offset += 2
                fields = []
                for _ in range(4):
                    length = struct.unpack_from("!H", raw, offset)[0]
                    offset += 2
                    if offset + length > len(raw):
                        raise ValueError("truncated authority")
                    fields.append(raw[offset : offset + length])
                    offset += length
                if (
                    family not in (256, 65535)
                    or family in records
                    or not fields[0]
                    or fields[1] != self.display[1:].encode("ascii")
                    or fields[2] != b"MIT-MAGIC-COOKIE-1"
                    or len(fields[3]) != 16
                ):
                    raise ValueError("unexpected authority record")
                records[family] = tuple(fields)
            return records[256], records.get(65535)
        except (OSError, ValueError, KeyError, struct.error):
            raise XpraSessionError("workspace Xauthority records are invalid") from None

    def _confirm_display_authority(self) -> None:
        # Xpra creates a fresh server cookie when it starts Xvfb/Xorg. The local
        # record is authoritative; a previously generated wildcard may be stale.
        local, wildcard = self._display_authority_records()
        if wildcard != local:
            line = "ffff " + " ".join(f"{len(v):04x} {v.hex()}" for v in local) + "\n"
            try:
                result = subprocess.run(
                    ["/usr/bin/xauth", "-f", str(self.authority), "nmerge", "-"],
                    input=line.encode("ascii"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError):
                raise XpraSessionError("workspace Xauthority synchronization failed") from None
            if result.returncode or self._display_authority_records() != (local, local):
                raise XpraSessionError("workspace Xauthority synchronization failed")
        # Test the actual socket and exact cookie, rather than merely seeing a
        # listener. Never retain the setup reply or any authority bytes in logs.
        name, cookie = local[2], local[3]
        request = b"l\0" + struct.pack("<HHHHH", 11, 0, len(name), len(cookie), 0)
        request += name + b"\0" * (-len(name) % 4) + cookie + b"\0" * (-len(cookie) % 4)

        def probe(remaining: float) -> None:
            before = self.x_socket.lstat()
            if not stat.S_ISSOCK(before.st_mode) or before.st_uid != os.getuid():
                raise ValueError("unowned X socket")
            deadline = time.monotonic() + min(2.0, remaining)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(min(2.0, remaining))
                connection.connect(os.fspath(self.x_socket))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                connection.settimeout(remaining)
                connection.sendall(request)
                reply = b""
                while len(reply) < 8:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    connection.settimeout(remaining)
                    data = connection.recv(8 - len(reply))
                    if not data:
                        raise ConnectionResetError(errno.ECONNRESET, "short setup response")
                    reply += data
                if reply[0] != 1 or not os.path.samestat(before, self.x_socket.lstat()):
                    raise ValueError("X11 authentication rejected")

        try:
            # X11 setup is a disposable readiness probe, not a GUI action.
            # Never retry an actual authentication rejection or changed owner.
            retry_before_dispatch(probe, budget=8.0)
        except (OSError, ValueError):
            raise XpraSessionError("workspace X11 authentication was not confirmed") from None

    def _verify_no_tcp_listener(self) -> None:
        process = self._process
        if not self.running or process is None:
            raise XpraSessionError("Xpra unexpectedly terminated")
        try:
            scoped = self._gui_audit.scoped_cgroup if self._gui_audit is not None else None
            if scoped is not None:
                # Inspect the contained process, not the proxy on the host.
                host = Path("/proc/self/ns/net").readlink()
                checked = False
                for pid in (scoped / "cgroup.procs").read_text(encoding="ascii").split():
                    if not pid.isdecimal():
                        raise XpraSessionError("Xpra scope has invalid process identities")
                    entry = Path("/proc") / pid
                    try:
                        if (entry / "ns/net").readlink() == host:
                            raise XpraSessionError("Xpra scope shares host networking")
                        for table in ("tcp", "tcp6"):
                            entries = (entry / "net" / table).read_text(encoding="ascii")
                            if any(row.split()[3] == "0A" for row in entries.splitlines()[1:]):
                                raise XpraSessionError("Xpra opened a forbidden TCP listener")
                    except FileNotFoundError:
                        continue  # Short-lived process exited during readback.
                    checked = True
                if not checked:
                    raise XpraSessionError("Xpra scope has no verifiable process")
                return
            inodes: set[str] = set()
            group = process.pid
            for entry in Path("/proc").iterdir():
                if not entry.name.isdecimal():
                    continue
                try:
                    if os.getpgid(int(entry.name)) != group:
                        continue
                    for fd in (entry / "fd").iterdir():
                        link = os.readlink(fd)
                        if link.startswith("socket:[") and link.endswith("]"):
                            inodes.add(link[8:-1])
                except (ProcessLookupError, PermissionError, FileNotFoundError):
                    continue
            for name in ("/proc/net/tcp", "/proc/net/tcp6"):
                with open(name, encoding="ascii") as stream:
                    next(stream)
                    for row in stream:
                        fields = row.split()
                        if len(fields) > 9 and fields[3] == "0A" and fields[9] in inodes:
                            raise XpraSessionError("Xpra opened a forbidden TCP listener")
        except XpraSessionError:
            raise
        except OSError:
            raise XpraSessionError("Xpra network policy could not be verified") from None

    @staticmethod
    def _protocol_accepting(path: Path, *, startup: bool = False) -> bool:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(0.15)
            try:
                connection.connect(os.fspath(path))
            except (ConnectionRefusedError, FileNotFoundError):
                return False
            except OSError as error:
                # A pressured socket is not evidence of an inactive socket:
                # only the startup poll may wait and try it again.
                if startup and transient_connection_error(error):
                    return False
                raise
        return True

    def _reconcile_dead_protocol_sockets(self) -> None:
        """Recover only inactive socket inodes inside the owned private directory."""
        try:
            entries = list(self.socket_dir.iterdir())
        except FileNotFoundError:
            return
        if not entries:
            return
        with open("/proc/net/unix", encoding="utf-8", errors="surrogateescape") as source:
            bound = {
                fields[7].strip() for line in source if len(fields := line.split(maxsplit=7)) == 8
            }
        inactive = {}
        for path in entries:
            before = path.lstat()
            if (
                not stat.S_ISSOCK(before.st_mode)
                or before.st_uid != os.getuid()
                or str(path) in bound
                or self._protocol_accepting(path)
            ):
                raise XpraSessionError("private Xpra socket is still live or cannot be verified")
            inactive[path] = before
        for path, before in inactive.items():
            after = path.lstat()
            if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
                raise XpraSessionError("private Xpra socket changed during recovery")
            path.unlink()

    def start(self) -> None:
        if self._process is not None or self._gui_audit_faulted:
            raise XpraSessionError("Xpra session unavailable until operator reconciliation")
        executable = shutil.which(self.binary)
        if executable is None:
            raise XpraSessionError("Xpra executable unavailable")
        if self.gui_audit_factory is not None:
            expected = os.environ.get("POTBOT_XPRA_SHA256", "")
            candidate = Path(executable)
            if (
                not re.fullmatch(r"[0-9a-f]{64}", expected)
                or candidate.is_symlink()
                or candidate.stat().st_mode & 0o022
            ):
                raise XpraSessionError("host Xpra executable is not operator pinned")
            with candidate.open("rb") as src:
                if hashlib.file_digest(src, "sha256").hexdigest() != expected:
                    raise XpraSessionError("host Xpra executable differs from operator pin")
        for directory in (
            self.host_runtime_root,
            self.socket_dir.parent,
            self.socket_dir,
            self.runtime_dir,
        ):
            if directory.is_symlink():
                raise XpraSessionError("symlinked Xpra runtime directory")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if directory.stat().st_uid != os.getuid():
                raise XpraSessionError("Xpra runtime directory owner mismatch")
            os.chmod(directory, 0o700)
        if self._stopped_cleanly and self._last_owned_socket is not None:
            owned_path, device, inode = self._last_owned_socket
            if owned_path.parent == self.socket_dir and not owned_path.is_symlink():
                try:
                    metadata = owned_path.lstat()
                    if (
                        metadata.st_uid == os.getuid()
                        and stat.S_ISSOCK(metadata.st_mode)
                        and metadata.st_dev == device
                        and metadata.st_ino == inode
                    ):
                        owned_path.unlink()
                except FileNotFoundError:
                    pass
        self._stopped_cleanly = False
        if self._log_custody is not None:
            self._log = self._log_custody.open(
                reconcile_sockets=self._reconcile_dead_protocol_sockets
            )
        else:
            if list(self.socket_dir.iterdir()) or os.path.lexists(self.log_path):
                raise XpraSessionError("stale Xpra session needs operator reconciliation")
            fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            self._log = os.fdopen(fd, "wb")
        self._log_owned = True
        try:
            argv = (executable, *self.command()[1:])
            launch_fds: tuple[int, ...] = ()
            if self.gui_audit_factory is not None:
                # Principal attribution: the graphical display is operator
                # infrastructure, not an unverified agent's personal heat bar.
                identity = hashlib.sha256(repr(argv).encode("utf-8")).hexdigest()
                self._gui_audit = self.gui_audit_factory(identity, uuid4())
                argv = self._gui_audit.command(argv)
                launch_fds = self._gui_audit.launch_fds
            self._process = subprocess.Popen(
                argv,
                cwd=self.root,
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                stdout=self._log,
                stderr=subprocess.STDOUT,
                pass_fds=launch_fds,
                start_new_session=True,
            )
            if self._gui_audit is not None:
                self._gui_audit.started(self._process.pid)
            deadline = time.monotonic() + self.startup_timeout
            poll_delay = 0.1
            while time.monotonic() < deadline:
                if not self.running:
                    raise XpraSessionError("Xpra exited before its display was ready")
                sockets = self.socket_files()
                if (
                    len(sockets) == 1
                    and self.x_socket.is_socket()
                    and self._protocol_accepting(sockets[0], startup=True)
                ):
                    self._verify_no_tcp_listener()
                    self._confirm_display_authority()
                    owned = sockets[0]
                    metadata = owned.lstat()
                    self._last_owned_socket = (owned, metadata.st_dev, metadata.st_ino)
                    return
                time.sleep(min(poll_delay, max(0.0, deadline - time.monotonic())))
                poll_delay = min(poll_delay * 2, 1.0)
            raise XpraSessionError("Xpra display and protocol socket startup timed out")
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        process = self._process
        self._process = None
        audit, self._gui_audit = self._gui_audit, None
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
        process_stopped = process is not None and process.poll() is not None
        audit_complete = audit is None
        if audit is not None:
            try:
                audit_complete = bool(audit.finish(confirmed_stopped=process_stopped))
            except Exception:
                audit_complete = False
        if not audit_complete:
            self._gui_audit_faulted = True
        if process_stopped and audit_complete:
            try:
                self._reconcile_dead_protocol_sockets()
            except (OSError, XpraSessionError):
                # Leave ambiguous sockets available for operator diagnosis.
                self._gui_audit_faulted = True
        if self._log is not None:
            if self._log_custody is not None:
                try:
                    self._log_custody.close(
                        self._log,
                        confirmed_stopped=process_stopped and not self._gui_audit_faulted,
                    )
                except BaseException:
                    # Preserve the private log and mark the display indeterminate.
                    self._gui_audit_faulted = True
            else:
                self._log.close()
            self._log = None
        if self._log_owned:
            if self._log_custody is None:
                # Legacy standalone Xpra remains unchanged, but managed Xpra
                # never writes to the shared workspace home.
                if self.log_path.is_file() and not self.log_path.is_symlink():
                    archived = self.log_path.with_name(f"xpra-{time.time_ns()}.log")
                    self.log_path.rename(archived)
            self._log_owned = False
        self._stopped_cleanly = process_stopped and audit_complete and not self._gui_audit_faulted
        # The subprocess owns its X11 and protocol sockets. Never delete unknown
        # sockets or restart on top of an ambiguous leftover display.
        for folder in (self.socket_dir, self.runtime_dir, self.socket_dir.parent):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
