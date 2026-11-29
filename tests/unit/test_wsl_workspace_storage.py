"""A native alias must prove the exact existing Windows artifact store."""

import hashlib
import ntpath
from pathlib import Path
from uuid import UUID

import pytest

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.shared_workspace_isolation import wsl_guest_preflight
from potbot.workspace_sandbox import WslWorkspaceStorage, _validate_wsl_workspace_mount

SOURCE = r"Z:\Workspace data\owned"
WORKSPACE = UUID("00000000-0000-0000-0000-000000001234")
TARGET = Path("/var/lib/potbot/workspace-storage") / WORKSPACE.hex


def mount_record(*, source=SOURCE, flags="rw,nosuid,nodev,noexec", filesystem="9p", root="/"):
    escaped = source.replace("\\", r"\134").replace(" ", r"\040")
    return (
        f"590 177 0:123 {root} {TARGET.as_posix()} {flags} - {filesystem} {escaped} "
        f"rw,aname=drvfs;path={source.replace(' ', r'\040')};metadata;uid=1000\n"
    )


def test_exact_scoped_mount_with_spaces_retains_the_registered_store():
    _validate_wsl_workspace_mount(mount_record(), SOURCE, TARGET)


@pytest.mark.parametrize("flags", ["rw", "rw,nodev,noexec", "rw,nosuid,noexec", "rw,nosuid,nodev"])
def test_storage_mount_requires_all_kernel_restrictions(flags):
    with pytest.raises(ScopeDeniedError):
        _validate_wsl_workspace_mount(mount_record(flags=flags), SOURCE, TARGET)


@pytest.mark.parametrize(
    "record",
    [
        "",
        mount_record(source=r"Z:\Other owner's data"),
        mount_record(filesystem="ext4"),
        mount_record(root="/subdirectory"),
        mount_record() + mount_record(),
        mount_record().replace("aname=drvfs", "aname=other"),
    ],
)
def test_changed_missing_or_ambiguous_mount_never_selects_native_storage(record):
    with pytest.raises(ScopeDeniedError):
        _validate_wsl_workspace_mount(record, SOURCE, TARGET)


@pytest.mark.parametrize("scoped", [False, True])
def test_registered_controller_storage_requires_the_scoped_execution_path(monkeypatch, scoped):
    storage = WslWorkspaceStorage(
        SOURCE, hashlib.sha256(ntpath.normcase(SOURCE).encode()).hexdigest(), WORKSPACE
    )
    monkeypatch.setattr(WslWorkspaceStorage, "verify", lambda self: TARGET)
    config = "[automount]\nenabled=false\nmountFsTab=false\n[interop]\nenabled=false\nappendWindowsPath=false\n"
    failures = wsl_guest_preflight(
        kernel_release="6.18.54-microsoft-standard-WSL2",
        config_text=config,
        mountinfo=mount_record(),
        scoped_worker=scoped,
        controller_storage=storage,
    )
    assert bool(failures) is not scoped


@pytest.mark.parametrize(
    "record",
    [
        mount_record(source=r"Z:\Changed"),
        mount_record(flags="rw"),
        mount_record() + "22 1 0:99 /C:/ /mnt/c rw - 9p C: rw\n",
        "",
    ],
)
def test_registered_storage_never_admits_changed_or_additional_windows_mounts(monkeypatch, record):
    storage = WslWorkspaceStorage(
        SOURCE, hashlib.sha256(ntpath.normcase(SOURCE).encode()).hexdigest(), WORKSPACE
    )
    monkeypatch.setattr(WslWorkspaceStorage, "verify", lambda self: TARGET)
    config = "[automount]\nenabled=false\nmountFsTab=false\n[interop]\nenabled=false\nappendWindowsPath=false\n"
    assert wsl_guest_preflight(
        kernel_release="6.18.54-microsoft-standard-WSL2",
        config_text=config,
        mountinfo=record,
        scoped_worker=True,
        controller_storage=storage,
    )
