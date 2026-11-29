"""Controller admission defers only shares the root scope removes before exec."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError
from potbot.tools import shared_workspace_isolation as isolation
from tests.unit.test_shared_workspace_isolation import context_launch as context_launch
from tests.unit.test_shared_workspace_isolation import seccomp_descriptors as seccomp_descriptors

CONFIG = "[automount]\nenabled=false\nmountFsTab=false\n[interop]\nenabled=false\nappendWindowsPath=false\n"
KERNEL = "6.18.54.1-microsoft-standard-WSL2"


@pytest.mark.parametrize(
    "point",
    [
        "/mnt/wsl/peer/workspace/models",
        r"/mnt/wsl/peer/workspace\040models",
        "/usr/lib/wsl/drivers",
    ],
)
def test_inherited_9p_shares_require_the_installed_scoped_launcher(point):
    mount = f"1 0 0:1 / {point} ro - 9p fixture ro"
    options = {"kernel_release": KERNEL, "config_text": CONFIG, "mountinfo": mount}
    assert isolation.wsl_guest_preflight(**options)
    assert isolation.wsl_guest_preflight(**options, scoped_worker=True) == ()


@pytest.mark.parametrize(
    "filesystem,point",
    [
        ("9p", "/mnt/c"),
        ("drvfs", "/mnt/wsl/peer/workspace"),
        ("9p", "/mnt/wsl"),
        ("9p", "/mnt/wsl-peer"),
    ],
)
def test_unknown_or_arbitrary_windows_mount_remains_refused(filesystem, point):
    inherited = "1 0 0:1 / /mnt/wsl/peer/models ro - 9p fixture ro\n"
    mount = inherited + f"2 0 0:2 / {point} ro - {filesystem} fixture ro"
    assert isolation.wsl_guest_preflight(
        kernel_release=KERNEL, config_text=CONFIG, mountinfo=mount, scoped_worker=True
    )


@pytest.mark.parametrize("with_space", [False, True])
def test_deferred_share_cannot_supply_models_or_another_guest_source(
    context_launch, monkeypatch, with_space
):
    prepare, runtime, *_ = context_launch
    point = "/mnt/wsl/potbot-inherited-fixture/workspace" + (" models" if with_space else "/models")
    encoded = point.replace(" ", r"\040")
    mount = f"1 0 0:1 / {encoded} ro - 9p fixture ro"
    original_read, original_exists = Path.read_text, Path.exists

    def read(path, *args, **kwargs):
        if str(path) == "/proc/sys/kernel/osrelease":
            return KERNEL
        if str(path) == "/etc/wsl.conf":
            return CONFIG
        if str(path) == "/proc/self/mountinfo":
            return mount
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(
        Path, "exists", lambda path: True if str(path) == "/etc/wsl.conf" else original_exists(path)
    )
    # Actual source admission occurs before descriptor allocation or any bind.
    with patch.object(isolation, "_seccomp_fd") as allocate:
        with pytest.raises(ScopeDeniedError, match="outside detached WSL shares"):
            prepare(selected=replace(runtime, shared_models=Path(point) / "weights"), scoped=True)
        allocate.assert_not_called()
    with pytest.raises(CapabilityUnavailableError, match="preflight"):
        prepare(scoped=False)
    launch = prepare(scoped=True)
    assert not any(point in value or encoded in value for value in launch.argv)
