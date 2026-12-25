"""Bound Chromium virtual reservations separately from kernel-accounted RAM.

Only the fixed browser executable and exact scoped recipe can request this
profile. The privileged leaf owner applies resident/swap ceilings before
exec. Ordinary tools retain their existing address-space limit.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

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


def controlled_browser_recipe(command: tuple[str, ...]) -> bool:
    """The audited fixed guest worker recipes, never arbitrary browser commands."""
    return command in _RECIPES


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


def _cgroup2_device() -> int:
    """Verify the trusted kernel mount, not a user-created directory tree."""
    root = Path("/sys/fs/cgroup")
    info = root.stat()
    if root.resolve(strict=True) != root or info.st_uid != 0 or info.st_mode & 0o022:
        raise CapabilityUnavailableError("Browser cgroup2 root is not protected")
    mount = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="ascii").splitlines():
        left, separator, right = line.partition(" - ")
        fields = left.split()
        if separator and len(fields) > 4 and fields[4] == str(root):
            mount.append(right.split()[0])
    if mount != ["cgroup2"]:
        raise CapabilityUnavailableError("Browser memory requires the verified cgroup2 mount")
    return info.st_dev


def _empty_bound_leaf(directory: int) -> None:
    # cgroup.events reflects descendants as well as direct cgroup.procs.
    fd = os.open("cgroup.events", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
    try:
        value = os.read(fd, 4097)
    finally:
        os.close(fd)
    if len(value) > 4096 or [
        line for line in value.splitlines() if line.startswith(b"populated ")
    ] != [b"populated 0"]:
        raise CapabilityUnavailableError("Browser cgroup is not confirmed empty")


def provision_browser_memory_controls(
    directory: int, argv: tuple[str, ...], *, delegated_uid: int, delegated_gid: int
) -> None:
    """Root broker only: take custody of two kernel controls of the bound empty leaf.

    The systemd keeper delegates creation of fresh cgroups to the operator.
    Linux may assign the new leaf's memory controls to that user. Transfer
    only these two descriptors, never a caller-selected path or an existing
    populated cgroup. Subsequent enforcement retains strict root-only checks.
    """
    if not _browser_profile(argv):
        return
    try:
        device = _cgroup2_device()
        leaf = os.fstat(directory)
        if (
            os.geteuid() != 0
            or min(delegated_uid, delegated_gid) <= 0
            or not stat.S_ISDIR(leaf.st_mode)
            or leaf.st_dev != device
            or (leaf.st_uid, leaf.st_gid) != (delegated_uid, delegated_gid)
            or leaf.st_mode & 0o022
        ):
            raise CapabilityUnavailableError("Browser memory leaf custody is not verified")
        _empty_bound_leaf(directory)
        for name in ("memory.max", "memory.swap.max"):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
            try:
                before = os.fstat(fd)
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_dev != device
                    or before.st_mode & 0o022
                    or (before.st_uid, before.st_gid)
                    not in ((0, 0), (delegated_uid, delegated_gid))
                ):
                    raise CapabilityUnavailableError("Browser memory control custody mismatch")
                if before.st_uid != 0:
                    os.fchown(fd, 0, 0)
                after = os.fstat(fd)
                if (
                    (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
                    or (after.st_uid, after.st_gid) != (0, 0)
                    or after.st_mode & 0o022
                ):
                    raise CapabilityUnavailableError(
                        "Browser memory controller custody not confirmed"
                    )
            finally:
                os.close(fd)
        _empty_bound_leaf(directory)
    except OSError as exc:
        raise CapabilityUnavailableError("Browser memory control provisioning unavailable") from exc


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
