"""S17: operator-private Xpra log custody, independent of every guest mount.

Native Agent logs use a private /var/logs/ai mount. Host
Xpra stdout can contain private internal details, so it is never placed under
shared /home or exposed through any guest, browser or public API.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, TypedDict
from uuid import uuid4

_MAX_ACTIVE = 64 * 1024 * 1024
_ARCHIVE = re.compile(r"xpra-([0-9]{10,20})-([0-9a-f]{32})\.log\Z")
_INSTANCE = re.compile(r"[0-9a-f]{32}\Z")
_LEGACY_LIVE = "xpra.log"
_LIVE = "xpra-leased.log"


class XpraLogInstance(TypedDict):
    namespace: str
    archived: int
    orphanedArchives: int
    active: bool
    requiresReconciliation: bool


class XpraLogInventory(TypedDict):
    schema: str
    instances: list[XpraLogInstance]
    requiresReconciliation: bool


class XpraLogError(RuntimeError):
    """Fail-closed log custody error; never includes private host paths."""


def _private_dir(path: Path) -> Path:
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        raise XpraLogError("operator log directory is not qualified")
    try:
        info = path.stat(follow_symlinks=False)
        if (
            path.resolve(strict=True) != path
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise XpraLogError("operator log directory has unsafe permissions")
    except OSError as exc:
        raise XpraLogError("operator log directory is unavailable") from exc
    return path


def _document(path: Path, max_bytes: int = 2048) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise XpraLogError("operator log receipt is invalid")
    meta = path.stat(follow_symlinks=False)
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_uid != os.getuid()
        or (stat.S_IMODE(meta.st_mode) & 0o077)
        or not 0 < meta.st_size <= max_bytes
    ):
        raise XpraLogError("operator log receipt is unqualified")
    try:

        def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
            out: dict[str, object] = {}
            for key, value in items:
                if key in out:
                    raise ValueError("duplicate receipt key")
                out[key] = value
            return out

        data = json.loads(path.read_bytes(), object_pairs_hook=pairs)
        if not isinstance(data, dict):
            raise ValueError("invalid JSON")
        return data
    except (OSError, ValueError, UnicodeError) as exc:
        raise XpraLogError("operator log receipt is corrupt") from exc


def _digest(path: Path, *, max_bytes: int = _MAX_ACTIVE) -> tuple[str, int]:
    if path.is_symlink() or not path.is_file():
        raise XpraLogError("Xpra log is not a regular file")
    meta = path.stat(follow_symlinks=False)
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_uid != os.getuid()
        or stat.S_IMODE(meta.st_mode) & 0o077
        or meta.st_size > max_bytes
    ):
        raise XpraLogError("Xpra log exceeds custody bounds")
    sha = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            sha.update(block)
    return sha.hexdigest(), meta.st_size


class XpraLogCustody:
    """One workspace/display's bounded operator-only log and immutable archives.

    New logs carry a writer lock inherited by Xpra through stdout and stderr.
    A restart can archive an interrupted log after its last writer exits.
    """

    def __init__(self, operator_root: Path, display_root: Path) -> None:
        base = _private_dir(Path(operator_root))
        guest = Path(display_root).resolve(strict=True)
        if (
            not guest.is_dir()
            or base == guest
            or base.is_relative_to(guest)
            or guest.is_relative_to(base)
        ):
            raise XpraLogError("operator logs overlap the display's filesystem")
        identifier = hashlib.sha256(os.fsencode(guest)).hexdigest()[:32]
        self.operator_root = base
        self.instance_dir = base / identifier
        if self.instance_dir.is_symlink():
            raise XpraLogError("Xpra instance logs were redirected")
        self.instance_dir.mkdir(mode=0o700, exist_ok=True)
        _private_dir(self.instance_dir)
        self.live_path = self.instance_dir / _LIVE
        self._inode: tuple[int, int] | None = None
        self._started = False
        self._faulted = False

    @classmethod
    def from_environment(cls, display_root: Path) -> XpraLogCustody:
        # Operator service controls environment. Production root should be a
        # private subtree of /var/logs/ai on the Linux/WSL2 operator host.
        name = os.environ.get("POTBOT_XPRA_LOG_ROOT", "/var/logs/ai/operator")
        return cls(Path(name), display_root)

    @contextmanager
    def _locked_instance(self) -> Iterator[None]:
        _private_dir(self.instance_dir)
        fd = os.open(self.instance_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError:
            raise XpraLogError("Xpra log custody is still in use") from None
        finally:
            os.close(fd)

    def _inventory(self) -> XpraLogInstance:
        inventory = inspect_xpra_logs(self.operator_root, limit=4096)
        return next(
            item for item in inventory["instances"] if item["namespace"] == self.instance_dir.name
        )

    def _linked_archive(self, live: os.stat_result) -> Path | None:
        if live.st_nlink == 1:
            return None
        matches = [
            entry
            for entry in self.instance_dir.iterdir()
            if _ARCHIVE.fullmatch(entry.name) and os.path.samestat(live, entry.lstat())
        ]
        if live.st_nlink != 2 or len(matches) != 1:
            raise XpraLogError("interrupted Xpra log has unexpected hard links")
        return matches[0]

    def open(self, *, reconcile_sockets: Callable[[], None] | None = None) -> BinaryIO:
        if self._started or self._faulted:
            raise XpraLogError("Xpra log custody cannot be reused")
        with self._locked_instance():
            selected = self._inventory()
            if os.path.lexists(self.instance_dir / _LEGACY_LIVE):
                raise XpraLogError("older Xpra log requires operator reconciliation")
            if selected["active"]:
                fd = os.open(self.live_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as old:
                    # The child's duplicated stdout keeps the previous writer
                    # locked even if the launching Python process crashed.
                    fcntl.flock(old.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    current = os.fstat(old.fileno())
                    if not os.path.samestat(current, self.live_path.lstat()):
                        raise XpraLogError("interrupted Xpra log changed during recovery")
                    linked = self._linked_archive(current)
                    unfinished = linked is not None and not linked.with_suffix(".log.json").exists()
                    if selected["orphanedArchives"] != int(unfinished):
                        raise XpraLogError("older Xpra log requires operator reconciliation")
                    if reconcile_sockets is not None:
                        reconcile_sockets()
                    os.fsync(old.fileno())
                    self._archive(interrupted=True, linked=linked)
            elif selected["orphanedArchives"]:
                raise XpraLogError("older Xpra log requires operator reconciliation")
            elif reconcile_sockets is not None:
                reconcile_sockets()
            fd = os.open(
                self.live_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                stat_result = os.fstat(fd)
                output = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            self._inode = stat_result.st_dev, stat_result.st_ino
            self._started = True
            return output

    @property
    def healthy(self) -> bool:
        if not self._started or self._faulted or self._inode is None:
            return False
        try:
            meta = self.live_path.stat(follow_symlinks=False)
            return (
                stat.S_ISREG(meta.st_mode)
                and (meta.st_dev, meta.st_ino) == self._inode
                and meta.st_uid == os.getuid()
                and not meta.st_mode & 0o077
                and meta.st_size <= _MAX_ACTIVE
            )
        except OSError:
            return False

    def _archive(self, *, interrupted: bool, linked: Path | None = None) -> None:
        sha, size = _digest(self.live_path)
        dest = linked or (self.instance_dir / f"xpra-{time.time_ns()}-{uuid4().hex}.log")
        archive = dest.name
        receipt_path = dest.with_suffix(".log.json")
        record = {
            "schema": "potbot-xpra-log/v2" if interrupted else "potbot-xpra-log/v1",
            "archive": archive,
            "sha256": sha,
            "size": size,
        }
        if interrupted:
            record["outcome"] = "interrupted"
        encoded = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
        # Keep the live inode until both the data and receipt are durable.
        # Its existing link identifies a restart interrupted during archiving.
        if linked is None:
            os.link(self.live_path, dest, follow_symlinks=False)
        if linked is None or not receipt_path.exists():
            fd = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as receipt:
                receipt.write(encoded)
                receipt.flush()
                os.fsync(receipt.fileno())
        dfd = os.open(self.instance_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
            self.live_path.unlink()
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def close(self, output: BinaryIO, *, confirmed_stopped: bool = True) -> None:
        """Keep the active log if scope shutdown is uncertain."""
        if not self._started or self._inode is None:
            raise XpraLogError("Xpra log was not opened by this owner")
        if self._faulted:
            raise XpraLogError("Xpra log custody already faulted")
        try:
            with self._locked_instance():
                output.flush()
                os.fsync(output.fileno())
                if not self.healthy:
                    raise XpraLogError("Xpra log changed or exceeded the byte limit")
                if confirmed_stopped:
                    self._archive(interrupted=False)
                else:
                    self._faulted = True
                output.close()
                self._started = False
        except BaseException:
            self._faulted = True
            try:
                output.close()
            except OSError:
                pass
            raise


def inspect_xpra_logs(operator_root: Path, *, limit: int = 256) -> XpraLogInventory:
    """Read-only host recovery index; never returns paths, raw contents or secrets."""
    if type(limit) is not int or not 1 <= limit <= 4096:
        raise XpraLogError("invalid log inventory limit")
    root = _private_dir(Path(operator_root))
    result: list[XpraLogInstance] = []
    for folder in sorted(root.iterdir(), key=lambda p: p.name):
        if len(result) >= limit:
            raise XpraLogError("operator log inventory bound exceeded")
        if not _INSTANCE.fullmatch(folder.name):
            raise XpraLogError("unexpected operator log namespace")
        _private_dir(folder)
        files = list(folder.iterdir())
        if len(files) > 1024:
            raise XpraLogError("operator log archive bound exceeded")
        active_names = {_LEGACY_LIVE, _LIVE} & {item.name for item in files}
        if len(active_names) > 1:
            raise XpraLogError("ambiguous active Xpra logs")
        live = bool(active_names)
        orphan = 0
        archived = 0
        known: set[str] = set()
        for entry in files:
            if entry.name in active_names:
                _digest(entry)
                continue
            if entry.name.endswith(".json"):
                archive = entry.name[:-5]
                if not _ARCHIVE.fullmatch(archive):
                    raise XpraLogError("unexpected archive receipt")
                receipt = _document(entry)
                fields = {"schema", "archive", "sha256", "size"}
                valid_schema = (
                    set(receipt) == fields and receipt["schema"] == "potbot-xpra-log/v1"
                ) or (
                    set(receipt) == fields | {"outcome"}
                    and receipt["schema"] == "potbot-xpra-log/v2"
                    and receipt["outcome"] == "interrupted"
                )
                if (
                    not valid_schema
                    or receipt["archive"] != archive
                    or type(receipt["size"]) is not int
                    or not 0 <= receipt["size"] <= _MAX_ACTIVE
                    or not isinstance(receipt["sha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])
                ):
                    raise XpraLogError("operator archive receipt is inconsistent")
                digest, size = _digest(folder / archive)
                if digest != receipt["sha256"] or size != receipt["size"]:
                    raise XpraLogError("operator archive content differs from receipt")
                known.add(archive)
                archived += 1
            elif not _ARCHIVE.fullmatch(entry.name):
                raise XpraLogError("unexpected operator log file")
        orphan = sum(1 for p in files if _ARCHIVE.fullmatch(p.name) and p.name not in known)
        result.append(
            {
                "namespace": folder.name,
                "archived": archived,
                "orphanedArchives": orphan,
                "active": live,
                "requiresReconciliation": live or orphan > 0,
            }
        )
    return {
        "schema": "potbot-xpra-logs-s17/v1",
        "instances": result,
        "requiresReconciliation": any(x["requiresReconciliation"] for x in result),
    }
