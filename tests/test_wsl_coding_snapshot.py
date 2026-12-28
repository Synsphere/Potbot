"""Controller staging tests. No runner registration, worker launch or write-back."""

import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.repository_snapshot import RepositorySnapshot, SnapshotProfile, _entry, _snapshot
from potbot.tools.wsl_coding_snapshot import stage_verified_controller_snapshot
from potbot.workspace_sandbox import WslWorkspaceStorage


def _baseline(raw: bytes = b"original") -> RepositorySnapshot:
    return _snapshot(
        [_entry("example.py", 0o644, raw, "file")],
        "a" * 40,
        "b" * 40,
        "working_tree",
        SnapshotProfile(),
        {},
    )


def test_unapproved_snapshot_fails_before_mount_lookup(tmp_path: Path) -> None:
    baseline = _baseline()
    storage = WslWorkspaceStorage("C:\\unavailable", "x", uuid4())
    with pytest.raises(ScopeDeniedError, match="approved source snapshot"):
        with stage_verified_controller_snapshot(storage, "demo", baseline, "x", tmp_path):
            pytest.fail("unapproved snapshot admitted")


@pytest.mark.skipif(
    sys.platform != "linux" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="requires non-root Linux native filesystem",
)
def test_stages_exact_bytes_and_preserves_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "source"
    source = root / "repository" / "demo" / "example.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"original")
    parent = tmp_path / "candidate-parent"
    parent.mkdir(mode=0o700)
    storage = WslWorkspaceStorage("C:\\test", "key", uuid4())
    monkeypatch.setattr(WslWorkspaceStorage, "verify", lambda self: root)
    baseline = _baseline()
    with stage_verified_controller_snapshot(
        storage, "demo", baseline, baseline.content_digest, parent
    ) as candidate:
        assert (candidate / "example.py").read_bytes() == b"original"
        (candidate / "example.py").write_bytes(b"new")
        assert source.read_bytes() == b"original"
    assert not candidate.exists()
    source.write_bytes(b"changed")
    with pytest.raises(StateMismatchError, match="differs"):
        with stage_verified_controller_snapshot(
            storage, "demo", baseline, baseline.content_digest, parent
        ):
            pytest.fail("different source bytes admitted")
    assert not list(parent.iterdir())
