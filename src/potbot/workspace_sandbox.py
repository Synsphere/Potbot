"""Durable workspace sandbox roots and filesystem confinement helpers.

A configured workspace owns exactly one canonical host directory. Potbot-controlled
repository copies, candidates, model assets, tools, caches, artifacts, receipts and
temporary files must stay below that directory. The selected execution backend is
still responsible for OS-level process isolation; path checks are an additional
fail-closed admission boundary, not a substitute for Bubblewrap/seccomp.
"""

from __future__ import annotations

import hashlib
import ntpath
import os
import re
import stat
import sys
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError

if TYPE_CHECKING:
    from potbot.persistence.database import Database

POLICY_VERSION = 1
_LAYOUT = (
    "repository",
    "candidates",
    "models",
    "tools",
    "dependencies",
    "environments",
    "builds",
    "tests",
    "artifacts",
    "receipts",
    "cache",
    "tmp",
    "logs",
)


def _linklike(path: Path) -> bool:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse)


def _canonical_root(value: str | os.PathLike[str] | Path, *, create: bool) -> Path:
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise InvalidInputError("Workspace sandbox root must be an explicit absolute path.")
    root = Path(os.path.abspath(root))
    if create:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not root.exists() or not root.is_dir():
        raise InvalidInputError("Workspace sandbox root must be an existing directory.")
    try:
        if _linklike(root):
            raise ScopeDeniedError("Workspace sandbox root cannot be a symlink or reparse point.")
    except OSError as error:
        raise ScopeDeniedError("Workspace sandbox root cannot be inspected safely.") from error
    resolved = root.resolve(strict=True)
    if resolved != root:
        raise ScopeDeniedError("Workspace sandbox root cannot traverse links or junctions.")
    if resolved.parent == resolved:
        raise ScopeDeniedError("A filesystem root cannot be used as a Potbot workspace sandbox.")
    return resolved


def root_key(root: Path) -> str:
    normalized = os.path.normcase(str(root)).encode("utf-8", "surrogatepass")
    return hashlib.sha256(normalized).hexdigest()


@dataclass(frozen=True, slots=True)
class WslWorkspaceStorage:
    """Registered controller storage; never an extra guest filesystem mount."""

    source: str
    expected_key: str
    workspace_id: UUID

    @property
    def root(self) -> Path:
        return Path("/var/lib/potbot/workspace-storage") / self.workspace_id.hex

    def verify(self) -> Path:
        return _wsl_windows_workspace_root(self.source, self.expected_key, self.workspace_id)

    def verify_mountinfo(self, raw: str) -> Path:
        target = self.verify()
        _validate_wsl_workspace_mount(raw, self.source, target)
        return target


@dataclass(frozen=True, slots=True)
class WorkspaceSandbox:
    root: Path
    policy_version: int = POLICY_VERSION
    wsl_storage: WslWorkspaceStorage | None = None

    @classmethod
    def prepare(cls, value: str | os.PathLike[str] | Path) -> WorkspaceSandbox:
        sandbox = cls(_canonical_root(value, create=True))
        sandbox.ensure_layout()
        return sandbox

    @classmethod
    def existing(cls, value: str | os.PathLike[str] | Path) -> WorkspaceSandbox:
        return cls(_canonical_root(value, create=False))

    @property
    def key(self) -> str:
        return root_key(self.root)

    def path(self, area: str) -> Path:
        if area not in _LAYOUT:
            raise InvalidInputError("Unknown workspace sandbox area.")
        return self.root / area

    def ensure_layout(self) -> None:
        for area in _LAYOUT:
            directory = self.root / area
            if directory.exists():
                if not directory.is_dir() or _linklike(directory):
                    raise ScopeDeniedError("Workspace sandbox layout contains an unsafe path.")
            else:
                directory.mkdir(mode=0o700)
            if directory.resolve(strict=True).parent != self.root:
                raise ScopeDeniedError("Workspace sandbox layout cannot traverse links.")

    def confine(
        self,
        value: str | os.PathLike[str] | Path,
        *,
        area: str | None = None,
        must_exist: bool = False,
    ) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise InvalidInputError("Sandbox-managed paths must be explicit absolute paths.")
        path = Path(os.path.abspath(path))
        boundary = self.root if area is None else self.path(area)
        try:
            resolved = path.resolve(strict=must_exist)
        except OSError as error:
            raise ScopeDeniedError("Sandbox-managed path cannot be resolved safely.") from error
        try:
            resolved.relative_to(boundary)
        except ValueError:
            label = area or "workspace"
            raise ScopeDeniedError(f"Path is outside the workspace {label} sandbox area.") from None
        # Existing link/junction endpoints are never accepted as privileged roots.
        if path.exists() and _linklike(path):
            raise ScopeDeniedError("Sandbox-managed paths cannot be links or reparse points.")
        return resolved

    def runtime_environment(self) -> dict[str, str]:
        self.ensure_layout()
        home = self.path("environments") / "home"
        tmp = self.path("tmp") / "process"
        cache = self.path("cache")
        for directory in (home, tmp, cache):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.confine(directory, must_exist=True)
        return {
            "HOME": str(home),
            "TMPDIR": str(tmp),
            "TMP": str(tmp),
            "TEMP": str(tmp),
            "XDG_CACHE_HOME": str(cache / "xdg"),
            "HF_HOME": str(cache / "huggingface"),
            "HUGGINGFACE_HUB_CACHE": str(cache / "huggingface" / "hub"),
            "TRANSFORMERS_CACHE": str(cache / "transformers"),
            "TORCH_HOME": str(cache / "torch"),
            "UV_CACHE_DIR": str(cache / "uv"),
            "PIP_CACHE_DIR": str(cache / "pip"),
            "CARGO_HOME": str(self.path("dependencies") / "cargo"),
            "npm_config_cache": str(cache / "npm"),
            "POTBOT_WORKSPACE_SANDBOX": str(self.root),
        }


def _validate_wsl_workspace_mount(raw: str, source: str, target: Path) -> None:
    def decode(value: str) -> str:
        return re.sub(r"\\(040|011|012|134)", lambda match: chr(int(match[1], 8)), value)

    matches = []
    for line in raw.splitlines():
        left, separator, right = line.partition(" - ")
        columns = left.split()
        if len(columns) >= 6 and decode(columns[4]) == target.as_posix():
            matches.append((columns, right.split() if separator else []))
    if len(matches) != 1:
        raise ScopeDeniedError("Workspace has no unique exact native storage mount.")
    columns, filesystem = matches[0]
    if (
        columns[3] != "/"
        or len(filesystem) != 3
        or filesystem[0] != "9p"
        or decode(filesystem[1]) != source
        or not {"rw", "nosuid", "nodev", "noexec"} <= set(columns[5].split(","))
        or "aname=drvfs;path=" + source + ";" not in decode(filesystem[2])
    ):
        raise ScopeDeniedError("Native workspace mount differs from its registered Windows root.")


def _wsl_windows_workspace_root(value: str, expected_key: str, workspace_id: UUID) -> Path:
    windows = PureWindowsPath(value)
    if (
        sys.platform != "linux"
        or not windows.is_absolute()
        or not re.fullmatch(r"[A-Za-z]:", windows.drive)
        or len(windows.parts) < 2
        or ".." in windows.parts
        or str(windows) != value
        or any(character in value for character in "\0\r\n;")
        or hashlib.sha256(ntpath.normcase(value).encode("utf-8", "surrogatepass")).hexdigest()
        != expected_key
    ):
        raise ScopeDeniedError("Native storage requires the unchanged Windows workspace identity.")
    parent = Path("/var/lib/potbot/workspace-storage")
    for path in (parent, *parent.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ScopeDeniedError("Native workspace mount parent must be administrator-owned.")
    target = parent / workspace_id.hex
    with Path("/proc/self/mountinfo").open(encoding="utf-8") as reader:
        mounts = reader.read(1024 * 1024 + 1)
    if len(mounts) > 1024 * 1024:
        raise ScopeDeniedError("Native workspace mount evidence exceeded its bound.")
    _validate_wsl_workspace_mount(mounts, value, target)
    return target


def load_workspace_sandbox(database: Database, context: WorkspaceContext) -> WorkspaceSandbox:
    with database.transaction(context) as connection:
        row = connection.execute(
            "SELECT root_path,root_key,policy_version FROM workspace_sandboxes "
            "WHERE workspace_id=%s",
            (context.workspace_id,),
        ).fetchone()
    if row is None:
        raise ScopeDeniedError(
            "Workspace has no configured filesystem sandbox; configure it before local work."
        )
    if row["policy_version"] != POLICY_VERSION:
        raise ScopeDeniedError("Workspace sandbox policy version is not supported by this runtime.")
    mapped = sys.platform == "linux" and PureWindowsPath(row["root_path"]).is_absolute()
    storage = (
        WslWorkspaceStorage(row["root_path"], row["root_key"], context.workspace_id)
        if mapped
        else None
    )
    root = storage.verify() if storage is not None else row["root_path"]
    sandbox = replace(WorkspaceSandbox.existing(root), wsl_storage=storage)
    if not mapped and sandbox.key != row["root_key"]:
        raise ScopeDeniedError(
            "Workspace sandbox root identity no longer matches its registration."
        )
    sandbox.ensure_layout()
    return sandbox


def sandbox_record(sandbox: WorkspaceSandbox) -> dict[str, Any]:
    return {
        "root_path": str(sandbox.root),
        "root_key": sandbox.key,
        "policy_version": sandbox.policy_version,
        "areas": {name: str(sandbox.path(name)) for name in _LAYOUT},
    }
