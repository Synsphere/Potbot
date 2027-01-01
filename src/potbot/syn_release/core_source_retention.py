"""Bounded generated WSL core dependency inventory, not a user-data cleaner.

Normal bootstrap only reads and preflights. Explicit maintenance may remove
reviewed stale .venv materializations under the same bootstrap lock; source
trees, workspace data, caches, models, and evidence are never removed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

CORE_ROOT = Path("/var/lib/potbot/core-source")
GIB = 2**30
ESTIMATE_FLOOR = 2 * GIB
RESERVE = GIB
MAX_MATERIALIZATIONS = 3
LEGACY_LEDGER = ".retained-legacy-environments.json"
LEGACY_SCHEMA = "potbot.wsl-retained-legacy/1"
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_MAX_SCAN_FILES = 250_000
_MAX_PROC_BYTES = 8 * 1024 * 1024


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


class RetentionHeld(ValueError):
    """Only fixed source-authored reason strings may leave the process."""


def _need(ok: bool, message: str) -> None:
    if not ok:
        raise RetentionHeld(message)


def _directory(path: Path, uid: int) -> os.stat_result:
    info = path.lstat()
    _need(
        stat.S_ISDIR(info.st_mode)
        and not path.is_symlink()
        and not path.is_junction()
        and info.st_uid == uid
        and not info.st_mode & 0o022
        and path.resolve(strict=True) == path,
        "Generated directory ownership/path could not be verified",
    )
    return info


def _marker(path: Path, sha: str, uid: int) -> os.stat_result:
    p = path / ".potbot-source-sha256"
    info = p.lstat()
    _need(
        stat.S_ISREG(info.st_mode)
        and not p.is_symlink()
        and info.st_uid == uid
        and not info.st_mode & 0o022
        and info.st_size <= 80,
        "Generated source marker is not trusted",
    )
    _need(p.read_text(encoding="ascii").strip() == sha, "Source marker differs")
    return info


def _stamp(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _venv_inventory(source: Path, uid: int, gid: int) -> dict[str, Any]:
    root = source / ".venv"
    root_stat = _directory(root, uid)
    _need(root_stat.st_gid == gid, "Generated environment group differs")
    for name in ("pyvenv.cfg", "bin/python"):
        item = (root / name).lstat()
        _need(
            stat.S_ISREG(item.st_mode) and item.st_uid == uid and not item.st_mode & 0o022,
            "Generated Python environment identity differs",
        )
    seen: set[tuple[int, int]] = set()
    digest = hashlib.sha256()
    allocated = 0
    count = 0

    def scan_error(error: OSError) -> None:
        raise error

    for current, directories, files in os.walk(root, followlinks=False, onerror=scan_error):
        directories.sort()
        files.sort()
        for name in (*directories, *files):
            path = Path(current) / name
            info = path.lstat()
            count += 1
            _need(count <= _MAX_SCAN_FILES, "Generated environment inventory exceeds bound")
            _need(
                info.st_dev == root_stat.st_dev
                and info.st_uid == uid
                and info.st_gid in (0, gid)
                and not path.is_junction(),
                "Generated environment contains unknown storage/owner",
            )
            link = ""
            if stat.S_ISLNK(info.st_mode):
                # Linux venv lib64 -> lib is legitimate. Never follow links;
                # refuse links escaping this exact environment.
                link = os.readlink(path)
                _need(path.resolve(strict=False).is_relative_to(root), "Escaping environment link")
            else:
                _need(
                    (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                    and not info.st_mode & 0o022,
                    "Unknown or writable generated environment entry",
                )
            digest.update(
                _canonical(
                    [
                        path.relative_to(root).as_posix(),
                        _stamp(info),
                        info.st_mode,
                        info.st_uid,
                        info.st_gid,
                        link,
                    ]
                )
                + b"\n"
            )
            key = (info.st_dev, info.st_ino)
            # Never promise physical reclaimed bytes for shared hardlinks.
            if key not in seen and (not stat.S_ISREG(info.st_mode) or info.st_nlink == 1):
                allocated += getattr(info, "st_blocks", (info.st_size + 511) // 512) * 512
                seen.add(key)
    return {
        "allocated_bytes": allocated,
        "inventory_sha256": digest.hexdigest(),
        "root_stamp": _stamp(root_stat),
        "entry_count": count,
    }


def active_source_refs(root: Path, *, proc: Path = Path("/proc")) -> set[str]:
    """Detect real process references without retaining command lines or data."""
    _need(proc.is_dir(), "Cannot verify live guest process references")
    pattern = re.compile(re.escape(os.fsencode(str(root))) + rb"/([a-f0-9]{64})(?:/|\s|\x00|$)")
    refs: set[str] = set()

    def inspect(raw: bytes) -> None:
        refs.update(value.decode("ascii") for value in pattern.findall(raw))

    pids = [item for item in proc.iterdir() if item.name.isascii() and item.name.isdigit()]
    _need(len(pids) <= 8192, "Guest process inventory too large")
    for pid in pids:
        try:
            for name in ("exe", "cwd", "root"):
                try:
                    inspect(os.fsencode(os.readlink(pid / name)))
                except FileNotFoundError:
                    pass
            for name in ("cmdline", "maps"):
                try:
                    with (pid / name).open("rb") as source:
                        raw = source.read(_MAX_PROC_BYTES + 1)
                    _need(
                        len(raw) <= _MAX_PROC_BYTES,
                        "Guest process reference inventory exceeds bound",
                    )
                    inspect(raw)
                except FileNotFoundError:
                    pass
            try:
                fds = list((pid / "fd").iterdir())
                _need(len(fds) <= 4096, "Guest process file inventory exceeds bound")
                for entry in fds:
                    try:
                        inspect(os.fsencode(os.readlink(entry)))
                    except FileNotFoundError:
                        pass
            except FileNotFoundError:
                pass
        except ProcessLookupError:
            # Kernel process disappeared during observation.
            continue
    return refs


def _legacy_identity(root: Path, sha: str, uid: int) -> dict[str, Any]:
    """Seal a retained directory identity without trusting or traversing its contents."""
    _need(bool(_SHA.fullmatch(sha)), "Invalid legacy environment identity")
    source = root / sha
    source_info = _directory(source, uid)
    venv_info = _directory(source / ".venv", uid)
    try:
        marker = (source / ".potbot-source-sha256").lstat()
    except FileNotFoundError:
        marker = None
    if marker is not None:
        _need(
            stat.S_ISREG(marker.st_mode) and marker.st_uid == uid and not marker.st_mode & 0o022,
            "Untrusted legacy marker",
        )
    return {
        "source_stamp": _stamp(source_info),
        "venv_stamp": _stamp(venv_info),
        "marker_stamp": _stamp(marker) if marker is not None else None,
    }


def _legacy_ledger(root: Path, uid: int) -> dict[str, Any]:
    """Read only a protected one-time reviewed ledger; malformed ledgers fail closed."""
    path = root / LEGACY_LEDGER
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    _need(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == uid
        and not info.st_mode & 0o077
        and 0 < info.st_size <= 1024 * 1024
        and not path.is_symlink(),
        "Untrusted retained legacy ledger",
    )
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        raise RetentionHeld("Invalid retained legacy ledger") from None
    _need(
        isinstance(ledger, dict)
        and set(ledger) == {"schema", "entries"}
        and ledger["schema"] == LEGACY_SCHEMA
        and isinstance(ledger["entries"], dict)
        and len(ledger["entries"]) <= 10000
        and all(
            isinstance(k, str)
            and _SHA.fullmatch(k)
            and isinstance(v, dict)
            and set(v) == {"source_stamp", "venv_stamp", "marker_stamp"}
            for k, v in ledger["entries"].items()
        ),
        "Invalid retained legacy ledger",
    )
    return ledger["entries"]


def plan_retention(
    root: Path,
    current: str,
    gid: int,
    *,
    uid: int = 0,
    active: set[str],
    guest_free: int,
    host_free: int,
    active_verified: bool = True,
) -> dict[str, Any]:
    _need(bool(_SHA.fullmatch(current)), "Invalid current source hash")
    _directory(root, uid)
    _need(
        type(guest_free) is int and guest_free >= 0 and type(host_free) is int and host_free >= 0,
        "Invalid observed storage headroom",
    )
    known: dict[str, dict[str, Any]] = {}
    unknown = []
    for source in sorted(root.iterdir()):
        if not _SHA.fullmatch(source.name):
            continue
        # Never traverse a foreign source directory, even for inventory.
        if source.is_symlink() or source.is_junction():
            unknown.append(source.name)
            continue
        try:
            stamp = _directory(source, uid)
        except (ValueError, OSError):
            unknown.append(source.name)
            continue
        try:
            (source / ".venv").lstat()
        except FileNotFoundError:
            # A non-materialized source consumes no dependency slot.
            continue
        except OSError:
            unknown.append(source.name)
            continue
        try:
            marker = _marker(source, source.name, uid)
            record = _venv_inventory(source, uid, gid)
            known[source.name] = {
                **record,
                "source_stamp": _stamp(stamp),
                "marker_stamp": _stamp(marker),
            }
        except (ValueError, OSError, UnicodeError):
            unknown.append(source.name)
    # Never prune the newest other generated source, even if not currently
    # referenced. It remains a rollback candidate; legacy markers don't prove
    # that a prior venv was fully qualified.
    prior = sorted(
        (sha for sha in known if sha != current),
        key=lambda sha: (known[sha]["marker_stamp"][3], sha),
        reverse=True,
    )
    rollback = prior[0] if prior else None
    protected = {current, *active}
    if rollback is not None:
        protected.add(rollback)
    candidates = [{"source_sha256": sha, **known[sha]} for sha in sorted(set(known) - protected)]
    selection = {
        "schema": "potbot.wsl-core-venv-retention/1",
        "current": current,
        "rollback": rollback,
        "active": sorted(active),
        "active_verified": active_verified,
        "unknown": unknown,
        "candidates": candidates,
    }
    count = len(known) + len(unknown)
    # A reviewed legacy ledger retains old unverified directories without
    # adopting, deleting or using them. Only stable, inactive, non-current
    # identities are excluded from the *new-generation* slot count. Their
    # allocated bytes remain included in measured host/guest disk headroom.
    legacy = _legacy_ledger(root, uid)
    retained = []
    if active_verified:
        for sha in unknown:
            if sha not in legacy or sha in protected:
                continue
            try:
                if _legacy_identity(root, sha, uid) == legacy[sha]:
                    retained.append(sha)
            except (RetentionHeld, OSError):
                pass
    charged_count = count - len(retained)
    current_size = known.get(current, {}).get("allocated_bytes", 0)
    expected_size = max([ESTIMATE_FLOOR, *(x["allocated_bytes"] for x in known.values())])
    projected_peak = max(0, expected_size - current_size) + RESERVE
    # More than the cap when current already exists would require no new
    # generation; allow same-source repair if sufficient headroom.
    new_copy = current not in known and current not in unknown
    capacity_ok = min(guest_free, host_free) >= projected_peak
    slots_ok = not new_copy or charged_count < MAX_MATERIALIZATIONS
    return {
        **selection,
        "plan_sha256": _digest(selection),
        "materializations": count,
        "charged_materializations": charged_count,
        "retained_legacy": retained,
        "current_allocated_bytes": current_size,
        "projected_peak_bytes": projected_peak,
        "guest_free_bytes": guest_free,
        "host_free_bytes": host_free,
        "eligible_for_copy": capacity_ok and slots_ok,
        "reason": "ok"
        if capacity_ok and slots_ok
        else "insufficient_storage_headroom"
        if not capacity_ok
        else "generated_environment_retention_limit",
    }


def observe_plan(root: Path, current: str, gid: int, host_free: int) -> dict[str, Any]:
    try:
        active = active_source_refs(root)
        verified = True
    except (ValueError, OSError):
        # An unreadable process inventory cannot authorize cleanup. Retain
        # every known generation; normal bounded preflight can still assess space.
        active = {p.name for p in root.iterdir() if _SHA.fullmatch(p.name)}
        verified = False
    return plan_retention(
        root,
        current,
        gid,
        active=active,
        active_verified=verified,
        guest_free=shutil.disk_usage(root).free,
        host_free=host_free,
    )


_PLAN_SELECTION_KEYS = (
    "schema",
    "current",
    "rollback",
    "active",
    "active_verified",
    "unknown",
    "candidates",
)


def read_reviewed_plan(path: Path) -> dict[str, Any]:
    """Read an explicitly supplied, protected approval artifact, never arbitrary logs."""
    info = path.lstat()
    _need(
        path.is_absolute()
        and not path.is_symlink()
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and not info.st_mode & 0o077
        and 0 < info.st_size <= 1024 * 1024,
        "Reviewed plan artifact is not protected",
    )
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        _need(_stamp(os.fstat(handle.fileno())) == _stamp(info), "Reviewed plan artifact changed")
        raw = handle.read(1024 * 1024 + 1)
    _need(len(raw) <= 1024 * 1024, "Reviewed plan artifact exceeds bound")
    value = json.loads(raw)
    _need(isinstance(value, dict), "Reviewed plan artifact is invalid")
    return value


def approved_entries(
    plan: dict[str, Any],
    current: str,
    expected_plan: str,
    selected: list[str],
    reviewed_plan: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """Exact original selection, fresh identity and protections; no new authority."""
    _need(plan["active_verified"] is True, "Guest process references could not be verified")
    entries = {row["source_sha256"]: row for row in plan["candidates"]}
    if reviewed_plan is None:
        _need(plan["plan_sha256"] == expected_plan, "Reviewed retention plan changed")
    else:
        _need(
            all(key in reviewed_plan for key in _PLAN_SELECTION_KEYS),
            "Reviewed plan artifact is invalid",
        )
        original = {k: reviewed_plan[k] for k in _PLAN_SELECTION_KEYS}
        _need(
            original["schema"] == plan["schema"]
            and original["current"] == current
            and original["active_verified"] is True
            and _digest(original) == expected_plan
            and reviewed_plan.get("plan_sha256") == expected_plan,
            "Reviewed retention plan identity differs",
        )
        _need(isinstance(original["candidates"], list), "Reviewed candidates are invalid")
        old = {
            row["source_sha256"]: row
            for row in original["candidates"]
            if isinstance(row, dict) and isinstance(row.get("source_sha256"), str)
        }
        _need(
            len(old) == len(original["candidates"]) and all(sha in old for sha in selected),
            "Cleanup selection was not in the approved plan",
        )
        # A newly active, unknown or changed originally approved row is held;
        # unrelated stable approved rows need not await another huge inventory.
        selected_entries = {
            sha: entries[sha] for sha in selected if sha in entries and entries[sha] == old[sha]
        }
        _need(bool(selected_entries), "Approved environment changed or is now protected")
        return selected_entries
    _need(all(sha in entries for sha in selected), "Cleanup selection is protected or unknown")
    return {sha: entries[sha] for sha in selected}


def apply_reviewed(
    root: Path,
    current: str,
    gid: int,
    host_free: int,
    expected_plan: str,
    selected: list[str],
    *,
    reviewed_plan: dict[str, Any] | None = None,
) -> list[str]:
    """Explicit cold maintenance only. Serialize against normal source bootstrap."""
    from importlib import import_module

    fcntl = import_module("fcntl")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory_flag = getattr(os, "O_DIRECTORY", 0)
    _need(
        os.name == "posix"
        and bool(nofollow and directory_flag)
        and shutil.rmtree.avoids_symlink_attacks,
        "Safe directory deletion unavailable",
    )
    _need(
        bool(selected)
        and len(set(selected)) == len(selected)
        and all(_SHA.fullmatch(x) for x in selected),
        "Invalid reviewed cleanup selection",
    )
    _directory(root, 0)
    fd = os.open(root / ".retention.lock", os.O_CREAT | os.O_WRONLY | nofollow, 0o600)
    with os.fdopen(fd, "wb") as lock:
        _need(os.fstat(lock.fileno()).st_uid == 0, "Untrusted bootstrap lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = observe_plan(root, current, gid, host_free)
        entries = approved_entries(plan, current, expected_plan, selected, reviewed_plan)
        removed = []
        for sha in selected:
            if sha not in entries:
                print(
                    json.dumps(
                        {
                            "held_generated_environment": sha,
                            "reason": "Approved identity changed or became protected",
                        }
                    ),
                    file=sys.stderr,
                    flush=True,
                )
                continue
            _need(sha not in active_source_refs(root), "Selected environment became active")
            source = root / sha
            stamp = _directory(source, 0)
            marker = _marker(source, sha, 0)
            _need(
                _stamp(stamp) == entries[sha]["source_stamp"]
                and _stamp(marker) == entries[sha]["marker_stamp"],
                "Selected generated source identity changed",
            )
            observed = _venv_inventory(source, 0, gid)
            _need(
                all(observed[k] == entries[sha][k] for k in observed),
                "Selected environment changed",
            )
            parent = os.open(source, directory_flag | nofollow)
            try:
                _need(
                    _stamp(os.stat(".venv", dir_fd=parent, follow_symlinks=False))
                    == observed["root_stamp"],
                    "Selected environment identity changed",
                )
                shutil.rmtree(".venv", dir_fd=parent)
            finally:
                os.close(parent)
            _need(not (source / ".venv").exists(), "Generated environment removal incomplete")
            removed.append(sha)
            print(json.dumps({"removed_generated_environment": sha}), file=sys.stderr, flush=True)
        return removed


def retain_reviewed_legacy(
    root: Path, current: str, gid: int, host_free: int, expected_plan: str
) -> list[str]:
    """One-time explicit maintenance: retain old unknowns in place, never delete/adopt."""
    from importlib import import_module

    fcntl = import_module("fcntl")
    _directory(root, 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    _need(os.name == "posix" and bool(nofollow), "Safe legacy ledger creation unavailable")
    fd = os.open(root / ".retention.lock", os.O_CREAT | os.O_WRONLY | nofollow, 0o600)
    with os.fdopen(fd, "wb") as lock:
        _need(os.fstat(lock.fileno()).st_uid == 0, "Untrusted bootstrap lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = observe_plan(root, current, gid, host_free)
        _need(
            plan["active_verified"] and plan["plan_sha256"] == expected_plan,
            "Reviewed legacy plan changed",
        )
        _need(not (root / LEGACY_LEDGER).exists(), "Legacy ledger already exists")
        protected = {current, *plan["active"], plan["rollback"]}
        entries = {}
        for sha in plan["unknown"]:
            if sha in protected:
                continue
            try:
                entries[sha] = _legacy_identity(root, sha, 0)
            except (RetentionHeld, OSError):
                continue
        _need(bool(entries), "No stable unknown legacy directories to retain")
        _need(
            not set(entries).intersection(active_source_refs(root)),
            "Legacy environment became active",
        )
        payload = _canonical({"schema": LEGACY_SCHEMA, "entries": entries})
        path = root / LEGACY_LEDGER
        output = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        with os.fdopen(output, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        return sorted(entries)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--current", required=True)
    parser.add_argument("--service-gid", required=True, type=int)
    parser.add_argument("--host-free-bytes", required=True, type=int)
    parser.add_argument("--approve-plan-sha256")
    parser.add_argument("--retain-legacy-plan-sha256")
    parser.add_argument("--reviewed-plan-file", type=Path)
    parser.add_argument("--delete", action="append", default=[])
    args = parser.parse_args()
    try:
        _need(
            getattr(os, "geteuid", lambda: -1)() == 0,
            "Generated core retention requires guest root",
        )
        if args.retain_legacy_plan_sha256:
            _need(
                not (args.approve_plan_sha256 or args.delete or args.reviewed_plan_file),
                "Legacy retention and deletion are separate actions",
            )
            retained = retain_reviewed_legacy(
                CORE_ROOT,
                args.current,
                args.service_gid,
                args.host_free_bytes,
                args.retain_legacy_plan_sha256,
            )
            print(json.dumps({"retained_legacy_environments": retained}))
            return 0
        if args.approve_plan_sha256 or args.delete or args.reviewed_plan_file:
            removed = apply_reviewed(
                CORE_ROOT,
                args.current,
                args.service_gid,
                args.host_free_bytes,
                args.approve_plan_sha256 or "",
                args.delete,
                reviewed_plan=read_reviewed_plan(args.reviewed_plan_file)
                if args.reviewed_plan_file
                else None,
            )
            print(json.dumps({"removed_generated_environments": removed}))
            return 0
        plan = observe_plan(CORE_ROOT, args.current, args.service_gid, args.host_free_bytes)
        print(json.dumps(plan, sort_keys=True))
        return 0 if plan["eligible_for_copy"] else 31
    except (ValueError, OSError, RuntimeError) as error:
        detail = (
            str(error)
            if isinstance(error, RetentionHeld)
            else "Unclassified storage or process observation failure"
        )
        print(json.dumps({"error": type(error).__name__, "reason": detail, "retention_held": True}))
        return 32


if __name__ == "__main__":
    raise SystemExit(main())
