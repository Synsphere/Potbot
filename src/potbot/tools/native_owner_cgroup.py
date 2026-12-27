"""Private, metadata-only cgroup v2 reservation for a native owner session.

This host-only primitive deliberately has no process-launch API or registration.
It never reads process IDs, command lines, browser output or network data.
Only a root-owned dedicated subtree is accepted; each lease owns a fresh leaf.
"""

from __future__ import annotations

import errno
import hashlib
import os
import platform
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.browser_memory_limits import PHYSICAL_BYTES, _cgroup2_device

_CGROUP_MOUNT = Path("/sys/fs/cgroup")
_PIDS = 512
_JOIN = Path("/usr/local/libexec/potbot-cgroup-join")


def _require_join_pin(expected: str) -> None:
    if (
        not isinstance(expected, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected)
        or _JOIN.resolve(strict=True) != _JOIN
    ):
        raise CapabilityUnavailableError("Native owner join helper unqualified")
    for parent in _JOIN.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise CapabilityUnavailableError("Native owner join helper custody unavailable")
    fd = os.open(_JOIN, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o6022
            or not info.st_mode & stat.S_IXUSR
            or hashlib.file_digest(file, "sha256").hexdigest() != expected
        ):
            raise CapabilityUnavailableError("Native owner join helper differs from pin")


def _unavailable() -> CapabilityUnavailableError:
    return CapabilityUnavailableError("Native owner cgroup custody or controls unavailable")


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _protected(info: os.stat_result, device: int, *, directory: bool) -> bool:
    return (
        info.st_dev == device
        and info.st_uid == 0
        and info.st_gid == 0
        and not info.st_mode & 0o022
        and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    )


def _populated(raw: bytes) -> bool:
    rows = [line for line in raw.splitlines() if line.split(maxsplit=1)[:1] == [b"populated"]]
    if rows not in ([b"populated 0"], [b"populated 1"]):
        raise _unavailable()
    return rows == [b"populated 1"]


def _number(raw: bytes) -> int:
    if not raw.isdigit() or len(raw) > 20:
        raise _unavailable()
    return int(raw)


@dataclass(frozen=True, slots=True)
class NativeOwnerResourceMetadata:
    populated: bool
    resident_bytes: int
    peak_resident_bytes: int
    pids: int


class NativeOwnerCgroup:
    """One root-custodied, nondelegated leaf; not a generic cgroup manager.

    The host must fence all future process starts and reap the launch helper
    before retirement. An unconfirmed/failed retirement retains the leaf and
    descriptor; no other path or cgroup is ever targeted. No process can be
    dispatched by this class.
    """

    def __init__(self, root: Path) -> None:
        if (
            platform.system() != "Linux"
            or os.geteuid() != 0
            or not root.is_absolute()
            or not root.is_relative_to(_CGROUP_MOUNT)
            or root.name != "potbot-native-owner"
            or root.resolve(strict=True) != root
        ):
            raise _unavailable()
        self._lock = threading.RLock()
        self._closed = False
        self._join_claimed = False
        self._device = _cgroup2_device()
        self._root = root
        # Require all ancestors through the kernel mount to be root-owned.
        for path in (root, *root.parents):
            if not _protected(path.lstat(), self._device, directory=True):
                raise _unavailable()
            if path == _CGROUP_MOUNT:
                break
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        self._root_fd = os.open(root, flags)
        self._name = uuid4().hex
        self._fd = -1
        created = False
        try:
            if not _protected(os.fstat(self._root_fd), self._device, directory=True) or _identity(
                os.fstat(self._root_fd)
            ) != _identity(root.lstat()):
                raise _unavailable()
            os.mkdir(self._name, mode=0o700, dir_fd=self._root_fd)
            created = True
            self._fd = os.open(self._name, flags, dir_fd=self._root_fd)
            self._check()
            if self._is_populated():
                raise _unavailable()
            self._cap("memory.max", PHYSICAL_BYTES)
            self._cap("memory.swap.max", 0)
            self._cap("pids.max", _PIDS)
            # Verify all required controls at reservation, before any launch.
            self.snapshot()
            fd = self._open("cgroup.kill", os.O_WRONLY)
            os.close(fd)
            if self._is_populated():
                raise _unavailable()
        except BaseException:
            # Only remove our own inode, and only if the kernel confirms empty.
            if created and self._fd >= 0:
                try:
                    self._check()
                    if not self._is_populated():
                        os.rmdir(self._name, dir_fd=self._root_fd)
                except (OSError, CapabilityUnavailableError):
                    pass
            if self._fd >= 0:
                os.close(self._fd)
            os.close(self._root_fd)
            raise

    def _check(self) -> None:
        if self._closed:
            raise _unavailable()
        root = os.fstat(self._root_fd)
        leaf = os.fstat(self._fd)
        if (
            not _protected(root, self._device, directory=True)
            or not _protected(leaf, self._device, directory=True)
            or _identity(root) != _identity(self._root.lstat())
            or _identity(leaf)
            != _identity(os.stat(self._name, dir_fd=self._root_fd, follow_symlinks=False))
        ):
            raise _unavailable()

    def _open(self, name: str, flags: int) -> int:
        self._check()
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=self._fd)
        if not _protected(os.fstat(fd), self._device, directory=False):
            os.close(fd)
            raise _unavailable()
        return fd

    def _read(self, name: str) -> bytes:
        fd = self._open(name, os.O_RDONLY)
        try:
            data = os.read(fd, 4097)
            if len(data) > 4096:
                raise _unavailable()
            return data.strip()
        finally:
            os.close(fd)

    def _write(self, name: str, value: bytes) -> None:
        fd = self._open(name, os.O_WRONLY)
        try:
            if os.write(fd, value) != len(value):
                raise _unavailable()
        finally:
            os.close(fd)

    def _is_populated(self) -> bool:
        return _populated(self._read("cgroup.events"))

    def _cap(self, name: str, ceiling: int) -> None:
        current = self._read(name)
        target = ceiling if current == b"max" else min(_number(current), ceiling)
        if current != str(target).encode("ascii"):
            self._write(name, f"{target}\n".encode("ascii"))
        # Enforce the tighter existing ceiling as well, never just our maximum.
        if _number(self._read(name)) > target:
            raise _unavailable()

    def snapshot(self) -> NativeOwnerResourceMetadata:
        """Exact bounded numeric metadata only; no /proc or browser inspection."""
        with self._lock:
            self._check()
            for name, ceiling in (
                ("memory.max", PHYSICAL_BYTES),
                ("memory.swap.max", 0),
                ("pids.max", _PIDS),
            ):
                if _number(self._read(name)) > ceiling:
                    raise _unavailable()
            return NativeOwnerResourceMetadata(
                self._is_populated(),
                _number(self._read("memory.current")),
                _number(self._read("memory.peak")),
                _number(self._read("pids.current")),
            )

    def _claim_join_path(self) -> Path:
        """One-shot root-only reservation for the exact pinned host helper."""
        with self._lock:
            if self._join_claimed or self.snapshot().populated:
                raise _unavailable()
            fd = self._open("cgroup.procs", os.O_WRONLY)
            os.close(fd)
            self._check()
            self._join_claimed = True
            return self._root / self._name

    def retire(self, *, dispatch_fenced: bool, timeout: float = 5.0) -> bool:
        """After trusted host dispatch fence/reap, kill only this verified leaf.

        The flag is a host lifecycle assertion, not authorization from IPC or
        an agent. A caller MUST independently prove the launch helper cannot
        join after this method begins. False keeps the reservation fenced.
        """
        if (
            dispatch_fenced is not True
            or type(timeout) not in (int, float)
            or not 0 <= timeout <= 10
        ):
            return False
        with self._lock:
            if self._closed:
                return True
            try:
                self._check()
                if self._is_populated():
                    self._write("cgroup.kill", b"1\n")
                deadline = time.monotonic() + timeout
                while self._is_populated():
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.025)
                # Linux may briefly retain an empty leaf while kernel references
                # drain. Recheck custody and recursive population on every retry.
                # Never remove another directory or accept repopulation.
                while True:
                    self._check()
                    if self._is_populated():
                        return False
                    try:
                        os.rmdir(self._name, dir_fd=self._root_fd)
                        break
                    except OSError as error:
                        if error.errno != errno.EBUSY or time.monotonic() >= deadline:
                            return False
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            except (OSError, CapabilityUnavailableError):
                return False
            self._closed = True
            os.close(self._fd)
            os.close(self._root_fd)
            return True
