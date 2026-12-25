"""Actual Windows/NTFS immutable publication (no simulated Win32 API)."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.persistence.artifacts import ArtifactIntegrityError, LocalArtifactBackend
from potbot.persistence.windows_artifact_write import _Native, _pinned_directory

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows NTFS publication")


def _junction(link: Path, target: Path) -> None:
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, "local NTFS junction fixture unavailable"


def test_native_publish_empty_large_and_concurrent_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "nested root" / "objects"
    backend = LocalArtifactBackend(root)
    actor = uuid4()
    empty = backend.publish(actor, b"")
    assert backend.read(actor, empty) == b""
    data = bytes(range(256)) * 10000
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: backend.publish(actor, data), range(16)))
    assert all(row == results[0] for row in results)
    assert backend.read(actor, results[0]) == data
    assert backend.read_range(actor, results[0], 1023, 4096).data == data[1023:5119]
    assert not list(root.rglob(".pending-*"))


def test_native_existing_corruption_never_overwritten(tmp_path: Path) -> None:
    backend = LocalArtifactBackend(tmp_path / "objects")
    actor = uuid4()
    artifact = backend.publish(actor, b"abc")
    target = backend.root / artifact.locator
    target.write_bytes(b"xyz")
    with pytest.raises(ArtifactIntegrityError):
        backend.publish(actor, b"abc")
    assert target.read_bytes() == b"xyz"
    assert not list(backend.root.rglob(".pending-*"))


def test_native_root_ancestor_and_workspace_junction_denied(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = tmp_path / "junction"
    _junction(junction, outside)
    try:
        with pytest.raises(ArtifactIntegrityError):
            LocalArtifactBackend(junction / "must-not-create")
        assert not list(outside.iterdir())
    finally:
        junction.rmdir()
    backend = LocalArtifactBackend(tmp_path / "objects")
    actor = uuid4()
    linked = backend.root / str(actor)
    _junction(linked, outside)
    try:
        with pytest.raises(ArtifactIntegrityError):
            backend.publish(actor, b"must not leave root")
        assert not list(outside.iterdir())
    finally:
        linked.rmdir()


def test_native_existing_destination_junction_never_followed(tmp_path: Path) -> None:
    backend = LocalArtifactBackend(tmp_path / "objects")
    actor = uuid4()
    import hashlib

    destination = backend.root / backend.locator(actor, hashlib.sha256(b"abc").hexdigest())
    destination.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"unchanged")
    _junction(destination, outside)
    try:
        with pytest.raises(ArtifactIntegrityError):
            backend.publish(actor, b"abc")
        assert (outside / "sentinel").read_bytes() == b"unchanged"
        assert not list(destination.parent.glob(".pending-*"))
    finally:
        destination.rmdir()


def test_native_directory_handle_pins_ancestors(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    child = parent / "child"
    LocalArtifactBackend(child)
    with _pinned_directory(_Native(), child, create=False):
        with pytest.raises(OSError):
            parent.rename(tmp_path / "renamed")
        with pytest.raises(OSError):
            child.rename(parent / "renamed")
    assert child.is_dir()


def test_native_rename_failure_removes_only_exclusive_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = LocalArtifactBackend(tmp_path / "objects")
    actor = uuid4()

    def fail(*args: object) -> None:
        raise OSError("fixture rename failure")

    monkeypatch.setattr(_Native, "rename", fail)
    with pytest.raises(ArtifactIntegrityError):
        backend.publish(actor, b"uncommitted")
    assert not [p for p in backend.root.rglob("*") if p.is_file()]


def test_native_mandatory_readback_failure_never_reports_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = LocalArtifactBackend(tmp_path / "objects")
    actor = uuid4()

    def fail(*args: object) -> None:
        raise OSError("fixture readback failure")

    monkeypatch.setattr(_Native, "verify", fail)
    with pytest.raises(ArtifactIntegrityError):
        backend.publish(actor, b"unknown")
    assert not list(backend.root.rglob(".pending-*"))
    # An already published immutable orphan is safe; do not remove it.
    assert [p.read_bytes() for p in backend.root.rglob("*") if p.is_file()] == [b"unknown"]
