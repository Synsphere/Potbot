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


def browser_private_environment_admitted(
    options: tuple[str, ...], command: tuple[str, ...]
) -> bool:
    """Verify the exact private browser XDG exception at final dispatch.

    The ordinary environment checker does not grant arbitrary XDG_CONFIG_HOME
    access. This exception requires the fixed recipe, exact private tmpfs and
    directory setup, no writable host bind, and no later HOME/cache override.
    """
    ro_targets = [options[i + 2] for i in range(len(options) - 2) if options[i] == "--ro-bind"]

    def count_pair(key: str, value: str) -> int:
        return sum(options[i : i + 2] == (key, value) for i in range(len(options) - 1))

    workspace_private = ro_targets.count("/home") == 1 and count_pair("--tmpfs", "/home/.tmp") == 1
    agent_private = (
        "/home" not in ro_targets
        and count_pair("--tmpfs", "/home") == 1
        and count_pair("--dir", "/home/.tmp") == 1
        and len(
            [
                path
                for path in ro_targets
                if path.startswith("/home/")
                and path.count("/") == 2
                and not path.removeprefix("/home/").startswith(".")
            ]
        )
        == 1
    )
    if (
        not controlled_browser_recipe(command)
        or ro_targets.count("/") != 1
        or not (workspace_private or agent_private)
        or "--bind" in options
        or any(k in options for k in ("--bind-try", "--dev-bind", "--dev-bind-try"))
        or options.count("--clearenv") != 1
        or sum(
            options[i : i + len(BROWSER_PRIVATE_DIRS)] == BROWSER_PRIVATE_DIRS
            for i in range(len(options) - len(BROWSER_PRIVATE_DIRS) + 1)
        )
        != 1
    ):
        return False
    start = options.index("--clearenv")
    values = options[start + 1 :]
    if len(values) % 3 or any(values[i] != "--setenv" for i in range(0, len(values), 3)):
        return False
    pairs = [(values[i + 1], values[i + 2]) for i in range(0, len(values), 3)]
    if pairs.count(("XDG_CONFIG_HOME", BROWSER_HOME + "/config")) != 1:
        return False
    if sum(name == "XDG_CONFIG_HOME" for name, _ in pairs) != 1:
        return False
    final = dict(pairs)
    return (
        final.get("HOME") == BROWSER_HOME and final.get("XDG_CACHE_HOME") == BROWSER_HOME + "/cache"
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
