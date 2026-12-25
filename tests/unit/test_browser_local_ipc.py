"""Exact controlled browser IPC only; other X11 and network profiles stay denied."""

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.browser_local_ipc import browser_mount_admission
from potbot.tools.browser_memory_limits import controlled_browser_recipe
from potbot.tools.isolation import _seccomp_fd

RECIPE = (
    "/opt/potbot/browser/bin/python",
    "/opt/potbot/browser_worker.py",
    "--engine",
    "playwright",
)


def base(home="/home"):
    return [
        "bwrap",
        "--unshare-all",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/trusted/image",
        "/",
        "--bind",
        "/trusted/private-home",
        home,
        "--bind",
        "/trusted/staging",
        "/var/ai",
        "--bind",
        "/trusted/config",
        "/etc/ai",
        "--clearenv",
        "--proc",
        "/proc",
        "--",
        *RECIPE,
    ]


@pytest.mark.parametrize("home", ["/home", "/home/agent-uuid"])
def test_browser_has_no_writable_persistent_mount(home):
    args = base(home)
    locked = browser_mount_admission(args, RECIPE, home_destination=home)
    assert "--bind" not in locked
    assert ["--ro-bind", "/trusted/private-home", home] == locked[
        locked.index("/trusted/private-home") - 1 : locked.index("/trusted/private-home") + 2
    ]
    assert locked[locked.index("/var/ai") - 1 : locked.index("/var/ai") + 1] == [
        "--tmpfs",
        "/var/ai",
    ]
    assert locked[locked.index("/trusted/config") - 1] == "--ro-bind"
    assert locked[-len(RECIPE) :] == list(RECIPE) and locked.count("--unshare-all") == 1
    assert "--bind" in args  # caller's original launch remains immutable


@pytest.mark.parametrize(
    "mutation", ["network", "extra_bind", "wrong_recipe", "missing_home", "caps"]
)
def test_browser_mount_admission_requires_exact_private_namespace(mutation):
    args = base()
    if mutation == "network":
        args.insert(2, "--share-net")
    elif mutation == "extra_bind":
        args[2:2] = ["--bind", "/foreign", "/extra"]
    elif mutation == "wrong_recipe":
        args[-1] = "unapproved"
    elif mutation == "missing_home":
        args[args.index("/trusted/private-home") + 1] = "/not-home"
    elif mutation == "caps":
        args[args.index("ALL")] = "CAP_NET_ADMIN"
    with pytest.raises(CapabilityUnavailableError):
        browser_mount_admission(args, RECIPE, home_destination="/home")


def test_browser_recipe_exact_and_ipc_exclusive():
    assert controlled_browser_recipe(RECIPE)
    assert not controlled_browser_recipe(RECIPE + ("--extra",))
    assert not controlled_browser_recipe(("/bin/bash",))
    with pytest.raises(CapabilityUnavailableError, match="must not be combined"):
        _seccomp_fd(private_browser_unix=True, private_x11_unix=True)
