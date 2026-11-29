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


def test_context_projection_retains_storage_and_rechecks_its_source(tmp_path, monkeypatch):
    """Fake DB projections; real backend reconstruction and mount validation."""
    from types import SimpleNamespace
    from uuid import uuid4

    from potbot.context import object_projection, runtime_integration, skill_projection
    from potbot.domain.auth import WorkspaceContext
    from potbot.tools.shared_workspace_isolation import (
        SharedWorkspaceBubblewrapBackend,
        SharedWorkspaceRuntime,
    )

    monkeypatch.delenv("POTBOT_OPERATOR_REQUIRED", raising=False)
    paths = {key: tmp_path / key for key in ("rootfs", "home", "skills")}
    for path in paths.values():
        path.mkdir()
    runtime = SharedWorkspaceRuntime(
        "a" * 64, paths["rootfs"], paths["home"], "b" * 64, shared_skills=paths["skills"]
    )
    storage = WslWorkspaceStorage(
        SOURCE, hashlib.sha256(ntpath.normcase(SOURCE).encode()).hexdigest(), WORKSPACE
    )
    monitor = SimpleNamespace(require_active=lambda: None)
    original = SharedWorkspaceBubblewrapBackend(
        runtime, ai_monitor=monitor, controller_storage=storage
    )
    actor, agent = WorkspaceContext(WORKSPACE, uuid4()), uuid4()
    executor = SimpleNamespace(
        runtime=runtime,
        ledger=SimpleNamespace(path=tmp_path / "ledger.sqlite"),
        homes=SimpleNamespace(lookup=lambda *args: SimpleNamespace(directory="alice")),
        supervisor=SimpleNamespace(backend=original),
    )
    service = SimpleNamespace(provision_private=lambda *args, **kwargs: None)
    binding = runtime_integration.ContextExecutionBinding(object(), actor)
    binding.service = service
    projection, agent_projection = object(), object()
    closed = []

    class Projector:
        def __init__(self, *args):
            pass

        def sync(self, *args):
            pass

    class Manager:
        def __init__(self, **kwargs):
            pass

        def capture(self):
            return projection

        def capture_object(self, *args):
            return agent_projection

        def close(self):
            closed.append(True)

    monkeypatch.setattr(skill_projection, "SkillLibraryProjector", Projector)
    monkeypatch.setattr(object_projection, "ObjectContextProjector", Projector)
    monkeypatch.setattr(
        runtime_integration,
        "AgentContextLifecycle",
        lambda *args: SimpleNamespace(reconcile_existing=lambda *args: None),
    )
    monkeypatch.setattr(runtime_integration, "ContextProjectionManager", Manager)
    monkeypatch.setattr(
        runtime_integration,
        "AgentContextProjection",
        lambda *args: SimpleNamespace(inspect=lambda **kwargs: None),
    )
    monkeypatch.setattr(runtime_integration, "context_parent", lambda *args: tmp_path)
    monkeypatch.setattr(WslWorkspaceStorage, "verify", lambda self: TARGET)
    launch = binding.prepare(executor, actor, agent, uuid4())
    try:
        assert isinstance(launch.backend, SharedWorkspaceBubblewrapBackend)
        assert launch.backend is not original
        assert launch.backend.runtime.context_projection is projection
        assert launch.backend.controller_storage is storage
        assert launch.backend.ai_monitor is monitor
        options = {
            "kernel_release": "6.18.54-microsoft-standard-WSL2",
            "config_text": "[automount]\nenabled=false\nmountFsTab=false\n[interop]\nenabled=false\nappendWindowsPath=false\n",
            "controller_storage": launch.backend.controller_storage,
        }
        assert not wsl_guest_preflight(**options, mountinfo=mount_record(), scoped_worker=True)
        assert wsl_guest_preflight(
            **options, mountinfo=mount_record(source="Z:\\Changed"), scoped_worker=True
        )
        assert wsl_guest_preflight(**options, mountinfo=mount_record(), scoped_worker=False)
    finally:
        launch.close()
    assert closed == [True]
