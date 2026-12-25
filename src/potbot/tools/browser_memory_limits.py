"""Bound Chromium virtual reservations separately from kernel-accounted RAM.

Only the fixed browser executable and exact scoped recipe can request this
profile. The privileged leaf owner applies resident/swap ceilings before
exec. Ordinary tools retain their existing address-space limit.
"""

from __future__ import annotations

import os
import stat

from potbot.domain.errors import CapabilityUnavailableError
from potbot.domain.serialization import content_hash
from potbot.tools.isolation import IsolationLaunch

PHYSICAL_BYTES = 2 * 1024**3
# Chromium PartitionAlloc reserves multiple large PROT_NONE pools. This
# nonresident allowance is not a physical-memory or swap entitlement.
VIRTUAL_BYTES = 96 * 1024**3
_OLD_FLAG = f"--as={PHYSICAL_BYTES}"
_NEW_FLAG = f"--as={VIRTUAL_BYTES}"
_PREFIX = ("/opt/potbot/browser/bin/python", "/opt/potbot/browser_worker.py", "--engine")
_RECIPES = (
    (*_PREFIX, "playwright"),
    (*_PREFIX, "patchright"),
    (*_PREFIX, "patchright", "--stealth"),
)


def browser_virtual_launch(launch: IsolationLaunch, command: tuple[str, ...]) -> IsolationLaunch:
    # The calling supervisor has already checked the full isolation envelope.
    if (
        command not in _RECIPES
        or launch.argv[1:2] != (_OLD_FLAG,)
        or launch.argv[-len(command) :] != command
    ):
        raise CapabilityUnavailableError("Browser memory profile requires its exact scoped recipe")
    args = (launch.argv[0], _NEW_FLAG, *launch.argv[2:])
    return IsolationLaunch(
        args,
        launch.pass_fds,
        content_hash(
            {
                "base": launch.identity,
                "browser_virtual_bytes": VIRTUAL_BYTES,
                "browser_physical_bytes": PHYSICAL_BYTES,
                "browser_swap_bytes": 0,
            }
        ),
    )


def _browser_profile(argv: tuple[str, ...]) -> bool:
    if _NEW_FLAG not in argv:
        return False
    positions = [i for i, x in enumerate(argv) if x == _NEW_FLAG]
    i = positions[0]
    # argv is the monitored command: an immutable prlimit/bwrap prefix and a
    # fixed browser recipe suffix. Do not grant enlarged VA to any other task.
    if (
        len(positions) != 1
        or i == 0
        or argv[i - 1] not in {"/usr/bin/prlimit", "/bin/prlimit"}
        or argv[i + 4 : i + 6] not in (("--", "/usr/bin/bwrap"), ("--", "/bin/bwrap"))
        or not any(argv[-len(recipe) :] == recipe for recipe in _RECIPES)
    ):
        raise CapabilityUnavailableError("Unrecognized expanded browser memory profile")
    return True


def _open_kernel_file(directory: int, name: str, flags: int) -> int:
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        os.close(fd)
        raise CapabilityUnavailableError("Browser memory controller is not root-owned")
    return fd


def _read_kernel_file(directory: int, name: str) -> bytes:
    fd = _open_kernel_file(directory, name, os.O_RDONLY)
    try:
        raw = os.read(fd, 65537)
        if len(raw) > 65536:
            raise CapabilityUnavailableError("Browser memory controller record exceeded its bound")
        return raw.strip()
    finally:
        os.close(fd)


def _cap(directory: int, name: str, ceiling: int) -> None:
    raw = _read_kernel_file(directory, name)
    if raw == b"max":
        target = ceiling
    elif raw.isdigit():
        target = min(int(raw), ceiling)  # Never increase an existing tighter cap.
    else:
        raise CapabilityUnavailableError("Browser memory controller returned an invalid limit")
    if raw != str(target).encode("ascii"):
        fd = _open_kernel_file(directory, name, os.O_WRONLY | os.O_TRUNC)
        try:
            value = str(target).encode("ascii") + b"\n"
            if os.write(fd, value) != len(value):
                raise CapabilityUnavailableError("Browser memory limit write was incomplete")
        finally:
            os.close(fd)
    result = _read_kernel_file(directory, name)
    if not result.isdigit() or int(result) > ceiling:
        raise CapabilityUnavailableError("Browser memory ceiling did not take effect")


def enforce_browser_memory(directory: int, argv: tuple[str, ...]) -> None:
    """Root broker only, before starting anything in the pinned cgroup leaf."""
    if not _browser_profile(argv):
        return
    try:
        # Ordinary delegated cgroup.procs is not root-owned, unlike the
        # memory controller. Read it through the bound leaf and reject any
        # pre-existing member before applying limits. No live scope is changed.
        fd = os.open("cgroup.procs", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        try:
            if os.read(fd, 65537).strip():
                raise CapabilityUnavailableError("Browser cgroup is already populated")
        finally:
            os.close(fd)
        _cap(directory, "memory.max", PHYSICAL_BYTES)
        _cap(directory, "memory.swap.max", 0)
    except OSError as exc:
        raise CapabilityUnavailableError("Browser physical memory controller unavailable") from exc
