"""Both browser memory dimensions remain bounded, with fail-closed admission."""

import os

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import browser_memory_limits as limits
from potbot.tools.isolation import IsolationLaunch

RECIPE = (
    "/opt/potbot/browser/bin/python",
    "/opt/potbot/browser_worker.py",
    "--engine",
    "playwright",
)


def launch():
    return IsolationLaunch(
        (
            "/usr/bin/prlimit",
            f"--as={limits.PHYSICAL_BYTES}",
            "--cpu=3600",
            "--fsize=134217728",
            "--nofile=256",
            "--",
            "/usr/bin/bwrap",
            "--unshare-all",
            "--",
            *RECIPE,
        ),
        (3, 4),
        "old-id",
    )


def test_only_fixed_browser_command_gets_expanded_virtual_limit():
    base = launch()
    result = limits.browser_virtual_launch(base, RECIPE)
    assert result.argv[1] == f"--as={limits.VIRTUAL_BYTES}"
    assert result.argv[2:] == base.argv[2:]
    assert result.pass_fds == base.pass_fds
    assert result.identity != base.identity
    assert limits._browser_profile(("/usr/bin/strace", "--", *result.argv))
    assert not limits._browser_profile(base.argv)
    with pytest.raises(CapabilityUnavailableError):
        limits.browser_virtual_launch(base, ("/bin/bash",))
    with pytest.raises(CapabilityUnavailableError):
        limits._browser_profile(result.argv[:-4] + ("/bin/bash",))
    with pytest.raises(CapabilityUnavailableError):
        limits._browser_profile(result.argv + ("--as=" + str(limits.VIRTUAL_BYTES),))
    with pytest.raises(CapabilityUnavailableError):
        limits._browser_profile(("--as=" + str(limits.VIRTUAL_BYTES), *RECIPE))


@pytest.mark.skipif(os.name != "posix", reason="Linux cgroup fd semantics")
def test_physical_limit_and_zero_swap_before_dispatch(tmp_path, monkeypatch):
    # Mock kernel file ownership only; actual openat read/write and bound checks
    # exercise a disposable directory (not the machine's real cgroup).
    (tmp_path / "cgroup.procs").write_text("")
    (tmp_path / "memory.max").write_text("max\n")
    (tmp_path / "memory.swap.max").write_text("max\n")

    def open_test(directory, name, flags):
        return os.open(name, flags | os.O_NOFOLLOW, dir_fd=directory)

    monkeypatch.setattr(limits, "_open_kernel_file", open_test)
    argv = limits.browser_virtual_launch(launch(), RECIPE).argv
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        limits.enforce_browser_memory(fd, launch().argv)
        assert (tmp_path / "memory.max").read_text().strip() == "max"
        limits.enforce_browser_memory(fd, argv)
        assert int((tmp_path / "memory.max").read_text()) == limits.PHYSICAL_BYTES
        assert int((tmp_path / "memory.swap.max").read_text()) == 0
        (tmp_path / "memory.max").write_text("1073741824\n")
        limits.enforce_browser_memory(fd, argv)
        assert int((tmp_path / "memory.max").read_text()) == 1073741824
        (tmp_path / "cgroup.procs").write_text("123\n")
        with pytest.raises(CapabilityUnavailableError, match="populated"):
            limits.enforce_browser_memory(fd, argv)
        (tmp_path / "cgroup.procs").write_text("")
        (tmp_path / "memory.swap.max").unlink()
        with pytest.raises(CapabilityUnavailableError):
            limits.enforce_browser_memory(fd, argv)
    finally:
        os.close(fd)


def test_root_broker_provisions_only_two_controls_on_exact_empty_leaf(monkeypatch):
    import stat
    from types import SimpleNamespace

    argv = limits.browser_virtual_launch(launch(), RECIPE).argv
    owned = {
        41: SimpleNamespace(
            st_mode=stat.S_IFDIR | 0o755, st_dev=77, st_uid=1000, st_gid=69, st_ino=1
        ),
        43: SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_dev=77, st_uid=1000, st_gid=69, st_ino=3
        ),
        44: SimpleNamespace(
            st_mode=stat.S_IFREG | 0o644, st_dev=77, st_uid=1000, st_gid=69, st_ino=4
        ),
    }
    operations = []
    monkeypatch.setattr(limits, "_cgroup2_device", lambda: 77)
    monkeypatch.setattr(limits, "_empty_bound_leaf", lambda fd: operations.append(("empty", fd)))

    def open_control(name, flags, *, dir_fd):
        assert dir_fd == 41
        assert flags & limits.os.O_NOFOLLOW and flags & limits.os.O_CLOEXEC
        operations.append(("open", name))
        return {"memory.max": 43, "memory.swap.max": 44}[name]

    def transfer(fd, uid, gid):
        operations.append(("chown", fd, uid, gid))
        owned[fd].st_uid, owned[fd].st_gid = uid, gid

    # Replace the module's OS dependency only; changing the process-global os
    # module can interfere with pytest capture and other unrelated file handles.
    monkeypatch.setattr(
        limits,
        "os",
        SimpleNamespace(
            geteuid=lambda: 0,
            O_RDONLY=os.O_RDONLY,
            O_NOFOLLOW=0x10000,
            O_CLOEXEC=0x20000,
            fstat=lambda fd: owned[fd],
            open=open_control,
            fchown=transfer,
            close=lambda fd: operations.append(("close", fd)),
        ),
    )
    # ordinary commands never touch memory controls
    limits.provision_browser_memory_controls(
        41, launch().argv, delegated_uid=1000, delegated_gid=69
    )
    assert operations == []
    limits.provision_browser_memory_controls(41, argv, delegated_uid=1000, delegated_gid=69)
    assert operations == [
        ("empty", 41),
        ("open", "memory.max"),
        ("chown", 43, 0, 0),
        ("close", 43),
        ("open", "memory.swap.max"),
        ("chown", 44, 0, 0),
        ("close", 44),
        ("empty", 41),
    ]
    # A second validated call cannot transfer already root-owned files.
    operations.clear()
    limits.provision_browser_memory_controls(41, argv, delegated_uid=1000, delegated_gid=69)
    assert not any(op[0] == "chown" for op in operations)
    # Wrong device or writable/unexpected owner is never adopted.
    for field, value in (("st_dev", 78), ("st_uid", 1001), ("st_mode", stat.S_IFREG | 0o666)):
        current = getattr(owned[43], field)
        setattr(owned[43], field, value)
        operations.clear()
        with pytest.raises(CapabilityUnavailableError):
            limits.provision_browser_memory_controls(41, argv, delegated_uid=1000, delegated_gid=69)
        assert not any(op[0] == "chown" for op in operations)
        setattr(owned[43], field, current)
    # If empty-leaf check fails, absolutely no memory control is opened.
    operations.clear()

    def populated(_):
        raise CapabilityUnavailableError("not empty")

    monkeypatch.setattr(limits, "_empty_bound_leaf", populated)
    with pytest.raises(CapabilityUnavailableError, match="not empty"):
        limits.provision_browser_memory_controls(41, argv, delegated_uid=1000, delegated_gid=69)
    assert operations == []
