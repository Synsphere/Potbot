"""Authorization precedes Git even on the legacy scripted snapshot path."""

import base64
import json
import os
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, ScopeDeniedError
from potbot.tools import coding_linux, coding_sandbox
from potbot.tools.coding_sandbox import CodingSandbox
from potbot.tools.repository_snapshot import SnapshotProfile, _snapshot
from potbot.workspace_sandbox import WorkspaceSandbox


def test_unassigned_snapshot_and_changed_workspace_never_spawn(tmp_path, monkeypatch):
    workspace = WorkspaceSandbox(tmp_path / "active")
    workspace.path("repository").mkdir(parents=True, exist_ok=True)
    foreign = tmp_path / "other"
    foreign.mkdir()
    current = workspace
    worker = CodingSandbox(lambda: current, "repository")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("transport started"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("host Git started"))
    for denied in (foreign, workspace.root):
        with pytest.raises(ScopeDeniedError):
            worker.capture_state(denied, None, None)
    current = WorkspaceSandbox(foreign)
    with pytest.raises(ScopeDeniedError):
        worker.capture_state(workspace.path("repository"), None, None)


@pytest.mark.parametrize(("area", "relative"), [("repository", "."), ("tests", "demo")])
def test_legacy_snapshot_preserves_profile_and_active_area(tmp_path, monkeypatch, area, relative):
    workspace = WorkspaceSandbox(tmp_path)
    source = workspace.path(area) / relative
    source.mkdir(parents=True)
    workspace.path("tmp").mkdir()
    worker = CodingSandbox(lambda: workspace, "repository")
    profile = SnapshotProfile(excluded_paths=("private",))
    snapshot = _snapshot([], "a" * 40, "b" * 40, "committed", profile, {})

    def transport(argv, **kwargs):
        assert kwargs["cwd"] == workspace.root
        assert json.loads(kwargs["input"]) == {
            "area": area,
            "directory": relative,
            "operation": "capture",
            "input": {"profile": profile.to_dict(), "ref": "HEAD"},
        }
        assert argv[1:3] == ["-IB", "-c"]
        archive = workspace.root / argv[-2]
        assert archive.is_file() and archive.parent.parent == workspace.path("tmp")
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {
                    "exit": 0,
                    "output": base64.b64encode(snapshot.payload).decode(),
                    "isolation": "fixture",
                }
            ).encode(),
        )

    monkeypatch.setattr(
        coding_sandbox, "sys", SimpleNamespace(platform="linux", executable="python")
    )
    monkeypatch.setattr(subprocess, "run", transport)
    assert worker.capture_state(source, profile, "HEAD") == snapshot
    assert not list(workspace.path("tmp").iterdir())


@pytest.mark.parametrize(
    ("operation", "area", "relative", "read_only"),
    [
        ("capture", "repository", ".", True),
        ("fixture-create", "tests", ".", False),
        ("fixture-check", "tests", "fixture-" + "a" * 32, True),
        ("fixture-repair", "tests", "fixture-" + "a" * 32, False),
        ("fixture-cleanup", "tests", ".", False),
    ],
)
def test_snapshot_requires_read_only_backend_and_never_falls_back(
    tmp_path: Path, monkeypatch, operation, area, relative, read_only
):
    monkeypatch.chdir(tmp_path)
    root = Path.cwd()
    repo = root / area / relative
    repo.mkdir(parents=True)
    archive = root / "worker.pyz"
    request = {"operation": operation, "area": "candidates", "directory": relative}
    with pytest.raises(InvalidInputError):
        coding_linux.launch(archive, request)
    request["area"] = area

    def denied(**kwargs):
        assert kwargs["workspace_root"] == repo == kwargs["cwd"]
        assert kwargs["sandbox_root"] == root
        assert kwargs["read_only_workspace"] is read_only and kwargs["writable_roots"] == ()
        assert kwargs["read_only_roots"] == (archive,)
        assert kwargs["argv"][-1] == operation
        raise CapabilityUnavailableError("isolation absent")

    monkeypatch.setattr(coding_linux, "BubblewrapBackend", lambda: SimpleNamespace(prepare=denied))
    monkeypatch.setattr(
        os,
        "memfd_create",
        lambda name: os.open(root / name, os.O_RDWR | os.O_CREAT | os.O_EXCL),
        raising=False,
    )
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unsafe fallback"))
    with pytest.raises(CapabilityUnavailableError, match="isolation absent"):
        coding_linux.launch(archive, request)


def test_fixture_op_requires_workspace_tests_area_and_ownership(tmp_path, monkeypatch):
    workspace = WorkspaceSandbox(tmp_path)
    worker = CodingSandbox(lambda: workspace, "tests")
    target = workspace.path("tests") / ("fixture-" + "0" * 32)
    target.mkdir(parents=True)
    monkeypatch.setattr(worker, "_call", lambda *a, **kw: pytest.fail("unscoped fixture"))
    with pytest.raises(ScopeDeniedError):
        worker.fixture("create", tmp_path)
    for operation in ("cleanup", "repair", "check"):
        with pytest.raises(ScopeDeniedError):
            worker.fixture(operation, target)
        with pytest.raises(ScopeDeniedError):
            worker.fixture(operation, target.parent, token="0" * 64)
    with pytest.raises(InvalidInputError):
        worker.fixture("other", target)


def test_fixture_worker_code_is_absent_from_normal_coding_archive(tmp_path):
    for enabled in (True, False):
        archive = tmp_path / (str(enabled) + ".pyz")
        coding_sandbox.package(archive, fixture=enabled)
        with zipfile.ZipFile(archive) as bundle:
            assert ("potbot/evaluation/repository_fixture.py" in bundle.namelist()) is enabled
