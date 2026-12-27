"""Private host-only Xpra display for a single native-owner approval.

Not registered with the agent inventory, browser command interface, or generic
stream ticket authority. The trusted owner view adapter can consume exactly one
connected protocol socket; the browser receives only X11 and its authority.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import secrets
import socket
import stat
import struct
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerScope

if TYPE_CHECKING:
    from potbot.tools.native_owner_cgroup import NativeOwnerCgroup

_XPRA = Path("/usr/bin/xpra")
_JOIN = Path("/usr/local/libexec/potbot-cgroup-join")
_RANGE = range(950, 1000)


def native_owner_display_command(root: PurePosixPath, display: int) -> tuple[str, ...]:
    if (
        type(display) is not int
        or display not in _RANGE
        or not root.is_absolute()
        or ".." in root.parts
        or not re.fullmatch(r"/run/[A-Za-z0-9._/-]+", str(root))
        or len(os.fsencode(str(root / "protocol.sock"))) >= 104
    ):
        raise ScopeDeniedError("Invalid exclusive owner display identity")
    return (
        "/usr/bin/unshare",
        "--net",
        "--",
        "/usr/bin/xpra",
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
        "--dbus-control=no",
        "--dbus-launch=",
        "--http=no",
        "--html=off",
        "--sharing=no",
        "--lock=yes",
        "--readonly=no",
        "--clipboard=no",
        "--printing=no",
        "--file-transfer=no",
        "--notifications=no",
        "--system-tray=no",
        "--speaker=off",
        "--microphone=off",
        "--webcam=no",
        "--socket-permissions=600",
        f"--env=HOME={root}",
        f"--env=DISPLAY=:{display}",
        f"--env=XAUTHORITY={root / 'Xauthority'}",
        f"--env=XDG_RUNTIME_DIR={root / 'runtime'}",
        f"--socket-dir={root}",
        f"--socket-dirs={root}",
        f"--sessions-dir={root / 'sessions'}",
        f"--log-dir={root / 'runtime'}",
        f"--xvfb=/usr/bin/Xvfb -screen 0 1920x1080x24 +extension GLX +extension RANDR +extension RENDER +extension Composite -extension DOUBLE-BUFFER -nolisten tcp -noreset -auth {root / 'Xauthority'}",
        f"--bind={root / 'protocol.sock'}",
    )


def _identity(path: Path, *, kind: str, private: bool = True) -> tuple[int, int]:
    info = path.lstat()
    predicate = {"directory": stat.S_ISDIR, "file": stat.S_ISREG, "socket": stat.S_ISSOCK}[kind]
    if (
        path.resolve(strict=True) != path
        or info.st_uid != 0
        or (kind != "socket" and info.st_gid != 0)
        or not predicate(info.st_mode)
        or (private and stat.S_IMODE(info.st_mode) != (0o700 if kind == "directory" else 0o600))
        or (kind == "file" and info.st_nlink != 1)
    ):
        raise CapabilityUnavailableError("Native owner display custody changed")
    return info.st_dev, info.st_ino


def _require_xpra_pin(expected: str) -> None:
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise CapabilityUnavailableError("Native owner Xpra executable pin missing")
    for path in (_XPRA, *_XPRA.parents):
        info = path.lstat()
        if path.resolve(strict=True) != path or info.st_uid != 0 or info.st_mode & 0o022:
            raise CapabilityUnavailableError("Native owner Xpra executable custody changed")
    fd = os.open(_XPRA, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or hashlib.file_digest(source, "sha256").hexdigest() != expected
        ):
            raise CapabilityUnavailableError("Native owner Xpra executable pin differs")


class NativeOwnerDisplayLease:
    """A one-shot, root-custodied display; no production registration."""

    def __init__(
        self,
        *,
        scope: NativeOwnerScope,
        operator_root: Path,
        xpra_sha256: str,
        join_sha256: str,
        resources: NativeOwnerCgroup,
        still_approved: Callable[[], bool],
    ) -> None:
        from potbot.tools.native_owner_cgroup import NativeOwnerCgroup

        if (
            platform.system() != "Linux"
            or os.geteuid() != 0
            or not isinstance(scope, NativeOwnerScope)
            or not isinstance(resources, NativeOwnerCgroup)
            or not operator_root.is_absolute()
            or not operator_root.is_relative_to(Path("/run"))
            or operator_root == Path("/run")
            or not callable(still_approved)
        ):
            raise CapabilityUnavailableError(
                "Native owner display requires a private Linux operator root"
            )
        for parent in (operator_root, *operator_root.parents):
            info = parent.lstat()
            if (
                parent.resolve(strict=True) != parent
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 0
                or info.st_mode & 0o022
            ):
                raise CapabilityUnavailableError("Native owner display root is not root-custodied")
        self._parent = operator_root
        self._parent_identity = _identity(operator_root, kind="directory")
        self.scope = scope
        self.root = operator_root / scope.session.hex
        self.authority = self.root / "Xauthority"
        self._protocol = self.root / "protocol.sock"
        self._runtime = self.root / "runtime"
        self._sessions = self.root / "sessions"
        self._xpra_sha256 = xpra_sha256
        self._join_sha256 = join_sha256
        self._resources = resources
        self._dispatch_attempted = False
        self._group_retired = False
        self._owned_nodes: dict[Path, tuple[int, int]] = {}
        self._approved = still_approved
        self._lock = threading.RLock()
        self._process: subprocess.Popen[bytes] | None = None
        self._display_lock: int | None = None
        self._viewer: socket.socket | None = None
        self._claimed = False
        self._attempted = False
        self.failure_phase: str | None = None
        self._authority_phase = "authority-file"
        self._fenced = False
        self._retired = False
        self._metadata: tuple[tuple[int, int], ...] | None = None
        self._created_root: tuple[int, int] | None = None
        self.display = 0

    @property
    def _x_socket(self) -> Path:
        return Path(f"/tmp/.X11-unix/X{self.display}")

    @property
    def _x_lock(self) -> Path:
        return Path(f"/tmp/.X{self.display}-lock")

    def _claim_display(self) -> int:
        import fcntl

        for display in _RANGE:
            lock = self._parent / f"X{display}.lock"
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                _identity(lock, kind="file")
                if not os.path.samestat(os.fstat(fd), lock.lstat()):
                    raise CapabilityUnavailableError("Owner display lock changed")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if os.path.lexists(f"/tmp/.X11-unix/X{display}") or os.path.lexists(
                    f"/tmp/.X{display}-lock"
                ):
                    os.close(fd)
                    continue
                self._display_lock = fd
                return display
            except BlockingIOError:
                os.close(fd)
            except BaseException:
                os.close(fd)
                raise
        raise CapabilityUnavailableError("No exclusive owner display available")

    def _env(self) -> dict[str, str]:
        return {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "HOME": str(self.root),
            "XDG_RUNTIME_DIR": str(self._runtime),
            "DISPLAY": f":{self.display}",
            "XAUTHORITY": str(self.authority),
        }

    def _authority_records(self) -> dict[int, tuple[bytes, ...]]:
        before = _identity(self.authority, kind="file")
        with os.fdopen(os.open(self.authority, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            meta = os.fstat(source.fileno())
            if (meta.st_dev, meta.st_ino) != before:
                raise CapabilityUnavailableError("Native owner Xauthority changed")
            raw = source.read(4097)
        if not 0 < len(raw) <= 4096:
            raise CapabilityUnavailableError("Native owner Xauthority size invalid")
        records: dict[int, tuple[bytes, ...]] = {}
        offset = 0
        try:
            while offset < len(raw):
                family = struct.unpack_from("!H", raw, offset)[0]
                offset += 2
                fields = []
                for _ in range(4):
                    length = struct.unpack_from("!H", raw, offset)[0]
                    offset += 2
                    value = raw[offset : offset + length]
                    if len(value) != length:
                        raise ValueError()
                    fields.append(value)
                    offset += length
                if (
                    family not in (256, 65535)
                    or family in records
                    or fields[1] != str(self.display).encode()
                    or fields[2] != b"MIT-MAGIC-COOKIE-1"
                    or len(fields[3]) != 16
                ):
                    raise ValueError()
                records[family] = tuple(fields)
        except (struct.error, ValueError):
            raise CapabilityUnavailableError("Native owner authority scope invalid") from None
        return records

    def _confirm_authority(self) -> None:
        # Read only the fresh display's exact X11 authority records, never
        # an account secret or an existing user/agent browser credential.
        self._authority_phase = "authority-file"
        records = self._authority_records()
        local = records.get(256)
        wildcard = records.get(65535)
        current = local or wildcard
        if current is None:
            raise CapabilityUnavailableError("Native owner authority record missing")
        self._authority_phase = "authority-wildcard"
        if wildcard != current:
            line = "ffff " + " ".join(f"{len(value):04x} {value.hex()}" for value in current) + "\n"
            subprocess.run(
                ["/usr/bin/xauth", "-f", str(self.authority), "nmerge", "-"],
                input=line.encode("ascii"),
                env=self._env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            )
        if self._authority_records().get(65535) != current:
            raise CapabilityUnavailableError("Native owner authority synchronization failed")
        self._authority_phase = "authority-x11-setup"
        # Direct AF_UNIX X11 setup with one short read-only authentication
        # exchange. Unlike xdpyinfo, this cannot choose an abstract socket
        # in the wrong network namespace. Never retain the cookie or reply.
        name, cookie = current[2], current[3]
        request = b"l\0" + struct.pack("<HHHHH", 11, 0, len(name), len(cookie), 0)
        request += name + b"\0" * (-len(name) % 4) + cookie + b"\0" * (-len(cookie) % 4)
        before = _identity(self._x_socket, kind="socket", private=False)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and self._approved():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(min(2.0, max(0.1, deadline - time.monotonic())))
                try:
                    connection.connect(os.fspath(self._x_socket))
                except (ConnectionRefusedError, FileNotFoundError):
                    time.sleep(0.1)
                    continue
                connection.sendall(request)
                reply = bytearray()
                while len(reply) < 8:
                    part = connection.recv(8 - len(reply))
                    if not part:
                        raise CapabilityUnavailableError("Native owner X11 setup was truncated")
                    reply.extend(part)
                if (
                    reply[0] != 1
                    or _identity(self._x_socket, kind="socket", private=False) != before
                ):
                    raise CapabilityUnavailableError("Native owner X11 authentication rejected")
                return
        raise CapabilityUnavailableError("Native owner X11 setup unavailable")

    def _identities(self) -> tuple[tuple[int, int], ...]:
        return (
            _identity(self._parent, kind="directory"),
            _identity(self.root, kind="directory"),
            _identity(self._runtime, kind="directory"),
            _identity(self._sessions, kind="directory"),
            _identity(self.authority, kind="file"),
            _identity(self._protocol, kind="socket"),
            _identity(self._x_socket, kind="socket", private=False),
        )

    def _protocol_ready(self) -> bool:
        if (
            not self._protocol.is_socket()
            or not self._x_socket.is_socket()
            or not self.authority.stat().st_size
        ):
            return False
        # Xpra creates Xauthority during startup. Wait for its private protocol
        # listener to accept before inspecting the final scoped cookie.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            try:
                probe.connect(os.fspath(self._protocol))
            except (ConnectionRefusedError, FileNotFoundError, TimeoutError):
                return False
        return True

    def _private_network(self) -> bool:
        process = self._process
        if process is None or process.poll() is not None:
            return False
        proc = Path("/proc") / str(process.pid)
        if (proc / "ns/net").stat().st_ino == Path("/proc/self/ns/net").stat().st_ino:
            return False
        return not any(
            fields[3] == "0A"
            for table in ("tcp", "tcp6")
            for line in (proc / "net" / table).read_text(encoding="ascii").splitlines()[1:]
            if len(fields := line.split()) >= 4
        )

    def start(self) -> None:
        with self._lock:
            if self._attempted or self._fenced or not self._approved():
                raise StateMismatchError("Native owner display is not admitted")
            self._attempted = True
            phase = "root-custody"
            try:
                if _identity(self._parent, kind="directory") != self._parent_identity:
                    raise CapabilityUnavailableError("Native owner display root changed")
                from potbot.tools.native_owner_cgroup import _require_join_pin

                phase = "binary-pins"
                _require_xpra_pin(self._xpra_sha256)
                _require_join_pin(self._join_sha256)
                if self._resources.snapshot().populated:
                    raise StateMismatchError("Owner display cgroup already populated")
                phase = "root-reservation"
                self.root.mkdir(mode=0o700)
                self._created_root = _identity(self.root, kind="directory")
                self._runtime.mkdir(mode=0o700)
                self._sessions.mkdir(mode=0o700)
                phase = "display-reservation"
                self.display = self._claim_display()
                phase = "authority-reservation"
                fd = os.open(
                    self.authority, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
                os.close(fd)
                subprocess.run(
                    ["/usr/bin/xauth", "-f", str(self.authority)],
                    input=f"add :{self.display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n".encode(),
                    env=self._env(),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=True,
                )
                if (
                    not self._approved()
                    or os.path.lexists(self._x_socket)
                    or os.path.lexists(self._x_lock)
                ):
                    raise StateMismatchError("Native owner display reservation revoked or occupied")
                argv = native_owner_display_command(PurePosixPath(self.root), self.display)
                phase = "cgroup-claim"
                leaf = self._resources._claim_join_path()
                _require_join_pin(self._join_sha256)
                if not self._approved():
                    raise StateMismatchError("Owner display dispatch revoked")
                phase = "dispatch"
                self._dispatch_attempted = True
                self._process = subprocess.Popen(
                    (str(_JOIN), str(leaf), "--", *argv),
                    cwd=self.root,
                    env=self._env(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
                phase = "startup-wait"
                deadline = time.monotonic() + 90.0
                while time.monotonic() < deadline:
                    if not self._approved() or self._process.poll() is not None:
                        raise StateMismatchError("Native owner display startup interrupted")
                    if self._protocol_ready():
                        phase = "socket-custody"
                        self._owned_nodes = {
                            self._x_socket: _identity(self._x_socket, kind="socket", private=False),
                            self._x_lock: _identity(self._x_lock, kind="file", private=False),
                            self._protocol: _identity(self._protocol, kind="socket"),
                        }
                        phase = "authority-verification"
                        self._confirm_authority()
                        phase = "health-verification"
                        self._metadata = self._identities()
                        if not self.healthy():
                            raise CapabilityUnavailableError(
                                "Native owner display security check failed"
                            )
                        return
                    time.sleep(0.25)
                raise CapabilityUnavailableError("Native owner display startup timeout")
            except Exception:
                self.failure_phase = (
                    self._authority_phase if phase == "authority-verification" else phase
                )
                self.retire()
                raise CapabilityUnavailableError(
                    "Native owner exclusive display unavailable"
                ) from None

    def healthy(self) -> bool:
        with self._lock:
            try:
                return (
                    not self._fenced
                    and self._approved()
                    and self._metadata is not None
                    and self._identities() == self._metadata
                    and self._resources.snapshot().populated
                    and self._private_network()
                )
            except (OSError, CapabilityUnavailableError):
                return False

    def claim_viewer(self, scope: NativeOwnerScope) -> socket.socket:
        """One trusted host-only stream. Caller must have authenticated the owner."""
        with self._lock:
            if scope != self.scope or self._claimed or not self.healthy():
                raise ScopeDeniedError("Exclusive native owner viewer unavailable")
            self._claimed = True
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                connection.settimeout(3)
                connection.connect(os.fspath(self._protocol))
                if not self.healthy():
                    raise ScopeDeniedError("Native owner display changed during viewer claim")
                connection.settimeout(None)
                self._viewer = connection
                return connection
            except BaseException:
                connection.close()
                raise

    def fence_viewer(self) -> None:
        """Revoke the native input/view connection before browser teardown."""
        with self._lock:
            self._fenced = True
            if self._viewer is not None:
                try:
                    self._viewer.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self._viewer.close()
                self._viewer = None

    def retire(self) -> bool:
        with self._lock:
            self.fence_viewer()
            if self._retired:
                return True
            process = self._process
            try:
                if self._dispatch_attempted and process is None:
                    return False  # Spawn may still be joining; retain the fence.
                if process is not None:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=3)
                    if process.poll() is None:
                        return False
                # Xpra's child X server can escape its process group. The exact
                # pinned join helper puts both parent and descendants in the
                # dedicated leaf; retire it only once the helper is reaped.
                if not self._group_retired:
                    if not self._resources.retire(dispatch_fenced=True):
                        return False
                    self._group_retired = True
                if self.display:
                    for path in (self._x_socket, self._x_lock, self._protocol):
                        if not os.path.lexists(path):
                            continue
                        kind = "file" if path == self._x_lock else "socket"
                        identity = _identity(path, kind=kind, private=path == self._protocol)
                        if self._owned_nodes.get(path) != identity:
                            return False
                        if kind == "socket":
                            # No stale inode is removed while it accepts connections.
                            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                                probe.settimeout(0.2)
                                try:
                                    probe.connect(os.fspath(path))
                                except (ConnectionRefusedError, FileNotFoundError):
                                    pass
                                else:
                                    return False
                        if _identity(path, kind=kind, private=path == self._protocol) != identity:
                            return False
                        path.unlink()
                if self._created_root is not None:
                    if _identity(self.root, kind="directory") != self._created_root:
                        return False
                    if self.authority.exists():
                        _identity(self.authority, kind="file")
                        self.authority.unlink()
                if self._display_lock is not None:
                    os.close(self._display_lock)
                    self._display_lock = None
                self._retired = True
                return True
            except (OSError, subprocess.SubprocessError, CapabilityUnavailableError):
                return False
