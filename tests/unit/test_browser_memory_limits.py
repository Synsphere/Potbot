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
