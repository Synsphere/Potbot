"""Narrow, exact-recipe confinement for Chromium's private AF_UNIX listeners."""

from __future__ import annotations

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.browser_memory_limits import controlled_browser_recipe

BROWSER_HOME = "/home/.tmp/.potbot-browser-home"

BROWSER_PRIVATE_DIRS = (
    "--dir",
    BROWSER_HOME,
    "--dir",
    BROWSER_HOME + "/config",
    "--dir",
    BROWSER_HOME + "/cache",
)

BROWSER_PRIVATE_ENV = (
    "--setenv",
    "HOME",
    BROWSER_HOME,
    "--setenv",
    "XDG_CONFIG_HOME",
    BROWSER_HOME + "/config",
    "--setenv",
    "XDG_CACHE_HOME",
    BROWSER_HOME + "/cache",
)


def browser_mount_admission(
    args: list[str], command: tuple[str, ...], *, home_destination: str
) -> list[str]:
    """Keep persistent input files readable, never writable by a listening browser.

    Only the qualified rootfs and one existing home bind are accepted. A
    caller cannot add another writable host bind. The browser wrapper adds
    its private tmpfs and single read-only X11 and broker ingress *next*.
    Seccomp cannot examine sockaddr path memory, so the mount restriction is
    the other half of this capability; neither check alone admits a listener.
    """
    if (
        not controlled_browser_recipe(command)
        or tuple(args[-len(command) :]) != command
        or args.count("--unshare-all") != 1
        or "--share-net" in args
        or args.count("--clearenv") != 1
        or any(keyword in args for keyword in ("--bind-try", "--dev-bind", "--dev-bind-try"))
        or not any(args[i : i + 2] == ["--cap-drop", "ALL"] for i in range(len(args) - 1))
        or not any(args[i] == "--ro-bind" and args[i + 2] == "/" for i in range(len(args) - 2))
    ):
        raise CapabilityUnavailableError("Browser local IPC requires the exact private sandbox")
    result = list(args)
    homes = 0
    index = 0
    while index < len(result):
        if result[index] != "--bind":
            index += 1
            continue
        if index + 2 >= len(result):
            raise CapabilityUnavailableError("Malformed browser mount")
        target = result[index + 2]
        if target == home_destination:
            homes += 1
            result[index] = "--ro-bind"
        elif target == "/var/ai":
            result[index : index + 3] = ["--tmpfs", "/var/ai"]
            index += 2
            continue
        elif target == "/etc/ai":
            result[index] = "--ro-bind"
        else:
            raise CapabilityUnavailableError(
                "Browser cannot admit an additional writable host mount"
            )
        index += 3
    if homes != 1 or "--bind" in result:
        raise CapabilityUnavailableError("Browser needs one exact read-only persistent home")
    return result
