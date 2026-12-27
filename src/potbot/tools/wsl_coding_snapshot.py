"""Controller-only staging for an already approved, immutable coding snapshot.

The caller must obtain the baseline through the registered repository authority.
This module does not invoke Git, accept model-selected paths, launch the worker,
or write back to the registered source. Worker admission remains a separate
operation in a namespace without Windows filesystems.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.repository_snapshot import (
    RepositorySnapshot,
    _read_entry,
    materialize_snapshot,
    safe_relative_path,
    workspace_fingerprint,
)
from potbot.tools.temporary import TemporaryDirectory
from potbot.workspace_sandbox import WorkspaceSandbox, WslWorkspaceStorage

_NATIVE_FILESYSTEMS = frozenset({"ext4", "xfs", "btrfs", "tmpfs"})


def _native_parent(parent: Path) -> None:
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ScopeDeniedError("Coding staging requires a non-root Linux controller.")
    info = parent.lstat()
    if (
        parent.resolve(strict=True) != parent
        or not parent.is_absolute()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise ScopeDeniedError("Coding staging parent must be private controller-owned storage.")
    mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    if len(mounts) > 1024 * 1024:
        raise ScopeDeniedError("Coding staging mount evidence exceeded its bound.")
    candidates = []
    for row in mounts.splitlines():
        left, sep, right = row.partition(" - ")
        fields = left.split()
        if not sep or len(fields) < 6:
            continue
        point = Path(re.sub(r"\\(040|011|012|134)", lambda m: chr(int(m[1], 8)), fields[4]))
        if parent.is_relative_to(point):
            candidates.append((len(point.parts), right.split()[0]))
        elif point.is_relative_to(parent):
            raise ScopeDeniedError("Coding staging storage contains a nested mount.")
    candidates.sort(reverse=True)
    if (
        not candidates
        or candidates[0][1] not in _NATIVE_FILESYSTEMS
        or (len(candidates) > 1 and candidates[0][0] == candidates[1][0])
    ):
        raise ScopeDeniedError("Coding staging requires an unambiguous native Linux filesystem.")


@contextmanager
def stage_verified_controller_snapshot(
    storage: WslWorkspaceStorage,
    repository: str,
    baseline: RepositorySnapshot,
    approved_content_digest: str,
    candidate_parent: Path,
) -> Iterator[Path]:
    """Yield a private candidate, only after the approved source bytes match twice.

    The registered source is read only. The caller must execute any worker from
    an independent mount namespace in which the Windows source is not visible.
    No authority to launch or apply modifications is implied by successful staging.
    """
    if (
        not isinstance(storage, WslWorkspaceStorage)
        or not isinstance(baseline, RepositorySnapshot)
        or approved_content_digest != baseline.content_digest
        or baseline.manifest["submodules"]
        or baseline.manifest["source_kind"] not in {"committed", "working_tree"}
    ):
        raise ScopeDeniedError("An approved source snapshot is required.")
    name = safe_relative_path(repository)
    if "/" in name:
        raise ScopeDeniedError("Coding staging requires a registered repository name.")
    entries = json.loads(baseline.payload)["files"]
    if (
        not entries
        or len(entries) > 512
        or sum(entry["size"] for entry in entries) > 1024 * 1024
        or any(entry["kind"] != "file" for entry in entries)
        or len({entry["path"].casefold() for entry in entries}) != len(entries)
    ):
        raise ScopeDeniedError("Coding staging requires bounded, regular repository files.")
    _native_parent(candidate_parent)

    def confirm_source() -> None:
        root = storage.verify()
        source = WorkspaceSandbox.existing(root)
        repo = source.confine(root / "repository" / name, area="repository", must_exist=True)
        if repo != root / "repository" / name:
            raise ScopeDeniedError("Registered repository identity changed.")
        for entry in entries:
            actual = _read_entry(repo, entry["path"])
            if (
                actual is None
                or actual["kind"] != "file"
                or actual["sha256"] != entry["sha256"]
                or actual["size"] != entry["size"]
            ):
                raise StateMismatchError("Registered source differs from the approved snapshot.")
        storage.verify()

    confirm_source()
    with TemporaryDirectory(prefix="coding-stage-", dir=candidate_parent) as directory:
        candidate = Path(directory) / "candidate"
        materialize_snapshot(baseline, candidate)
        confirm_source()
        _native_parent(candidate_parent)
        if workspace_fingerprint(candidate) != approved_content_digest:
            raise StateMismatchError("Staged candidate differs from the approved snapshot.")
        yield candidate
