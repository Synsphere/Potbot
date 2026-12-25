"""Final launch fence for private browser-only XDG configuration."""

from dataclasses import replace

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.browser_local_ipc import BROWSER_HOME, BROWSER_PRIVATE_DIRS, BROWSER_PRIVATE_ENV
from potbot.tools.isolation import IsolationLaunch, require_isolated_launch

RECIPE = (
    "/opt/potbot/browser/bin/python",
    "/opt/potbot/browser_worker.py",
    "--engine",
    "playwright",
)


def launch(command=RECIPE, *, agent=False):
    home = (
        ("--tmpfs", "/home", "--dir", "/home/.tmp", "--ro-bind", "/trusted/agent", "/home/agent")
        if agent
        else ("--ro-bind", "/trusted/home", "/home", "--tmpfs", "/home/.tmp")
    )
    return IsolationLaunch(
        (
            "/usr/bin/prlimit",
            "--as=2147483648",
            "--cpu=3600",
            "--fsize=134217728",
            "--nofile=256",
            "--",
            "/usr/bin/bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/trusted/rootfs",
            "/",
            *home,
            *BROWSER_PRIVATE_DIRS,
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--clearenv",
            "--setenv",
            "HOME",
            "/home/agent" if agent else "/home",
            "--setenv",
            "PATH",
            "/usr/bin:/bin",
            *BROWSER_PRIVATE_ENV,
            "--chdir",
            "/home",
            "--seccomp",
            "3",
            "--json-status-fd",
            "4",
            "--",
            *command,
        ),
        (3, 4),
        "a" * 64,
    )


@pytest.mark.parametrize("agent", [False, True])
def test_fixed_private_browser_passes_final_validator(agent):
    require_isolated_launch(launch(agent=agent), RECIPE, 4, shared=True)


def test_generic_command_cannot_use_private_browser_environment():
    command = ("/bin/bash",)
    with pytest.raises(CapabilityUnavailableError):
        require_isolated_launch(launch(command), command, 4, shared=True)


@pytest.mark.parametrize(
    "mutation",
    [
        "config",
        "late_home",
        "late_cache",
        "duplicate_config",
        "wrong_tmpfs",
        "no_ro_root",
        "extra_writable",
        "private_dir_missing",
    ],
)
def test_mismatched_browser_mount_or_private_values_denied(mutation):
    base = launch()
    args = list(base.argv)
    if mutation == "config":
        args[args.index("XDG_CONFIG_HOME") + 1] = "/home/.config"
    elif mutation in {"late_home", "late_cache", "duplicate_config"}:
        key, value = {
            "late_home": ("HOME", "/home"),
            "late_cache": ("XDG_CACHE_HOME", "/var/ai/cache"),
            "duplicate_config": ("XDG_CONFIG_HOME", BROWSER_HOME + "/config"),
        }[mutation]
        index = args.index("--chdir")
        args[index:index] = ["--setenv", key, value]
    elif mutation == "wrong_tmpfs":
        args[args.index("--tmpfs") + 1] = "/wrong-private"
    elif mutation == "no_ro_root":
        args[args.index("/trusted/rootfs") + 1] = "/wrong-root"
    elif mutation == "extra_writable":
        index = args.index("--proc")
        args[index:index] = ["--bind", "/host", "/foreign"]
    elif mutation == "private_dir_missing":
        index = args.index(BROWSER_HOME + "/cache")
        del args[index - 1 : index + 1]
    with pytest.raises(CapabilityUnavailableError):
        require_isolated_launch(replace(base, argv=tuple(args)), RECIPE, 4, shared=True)
