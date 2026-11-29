"""Native Windows reads of objects published by the Linux artifact owner."""

from __future__ import annotations

import hashlib
import os
from uuid import uuid4

import pytest

from potbot.domain.errors import SourceUnavailableError
from potbot.persistence.artifacts import (
    ArtifactIntegrityError,
    LocalArtifactBackend,
    PublishedArtifact,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Native Windows artifact handles")


def installed(tmp_path):
    workspace = uuid4()
    payload = b"Native PixelCue result: bounded fixture bytes.\n"
    digest = hashlib.sha256(payload).hexdigest()
    backend = LocalArtifactBackend(tmp_path / "artifacts")
    artifact = PublishedArtifact(digest, len(payload), backend.locator(workspace, digest))
    path = backend.root / artifact.locator
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    return workspace, payload, backend, artifact, path


def test_windows_reads_and_verifies_the_complete_object_and_bounded_slice(tmp_path):
    workspace, payload, backend, artifact, _ = installed(tmp_path)
    assert backend.read(workspace, artifact) == payload
    result = backend.read_range(workspace, artifact, 7, 12)
    assert result.data == payload[7:19]
    assert result.verified_byte_length == len(payload)
    assert result.read_calls >= 2


@pytest.mark.parametrize("change", ["same-size-content", "size", "missing"])
def test_changed_native_object_never_returns_unverified_bytes(tmp_path, change):
    workspace, payload, backend, artifact, path = installed(tmp_path)
    if change == "same-size-content":
        path.write_bytes(b"x" * len(payload))
    elif change == "size":
        path.write_bytes(payload + b"x")
    else:
        path.unlink()
    with pytest.raises(ArtifactIntegrityError):
        backend.read(workspace, artifact)
    with pytest.raises(SourceUnavailableError if change == "missing" else ArtifactIntegrityError):
        backend.read_range(workspace, artifact, 0, 8)


def test_even_matching_content_cannot_be_read_through_a_symlink(tmp_path):
    workspace, payload, backend, artifact, path = installed(tmp_path)
    outside = tmp_path / "outside"
    outside.write_bytes(payload)
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("Windows symlink privilege is unavailable")
    with pytest.raises(ArtifactIntegrityError):
        backend.read(workspace, artifact)
