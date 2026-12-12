"""Preserve one interrupted probe for a fresh run after a proven cold WSL stop."""

import os
import re
import stat
import sys
from pathlib import Path

from potbot.domain.errors import CapabilityUnavailableError


def retain_interrupted_probe(root: Path, owner: int) -> None:
    """Called only by the root launcher after the Windows ownership/stop check.

    Keep every byte. Never move a completed report, an unmarked directory,
    or a second interrupted attempt for the same qualification key.
    """
    pending = root / ".qualification-in-progress"
    report = root / "summary.json"
    archived = root.with_name(".interrupted-" + root.name)
    parent = root.parent.lstat()
    folder = root.lstat()
    marker = pending.lstat()
    if (
        not re.fullmatch("[0-9a-f]{64}", root.name)
        or root.resolve(strict=True) != root
        or parent.st_uid != os.geteuid()
        or parent.st_mode & 0o022
        or not stat.S_ISDIR(folder.st_mode)
        or folder.st_uid != owner
        or folder.st_mode & 0o077
        or not stat.S_ISREG(marker.st_mode)
        or marker.st_uid != os.geteuid()
        or marker.st_nlink != 1
        or marker.st_size
        or marker.st_mode & 0o077
        or os.path.lexists(report)
        or os.path.lexists(archived)
    ):
        raise CapabilityUnavailableError("Interrupted qualification needs operator reconciliation")
    root.rename(archived)
    print(
        f"[Potbot WSL] Retained {archived.name} after cold stop. Repeating signed qualification.",
        file=sys.stderr,
        flush=True,
    )
