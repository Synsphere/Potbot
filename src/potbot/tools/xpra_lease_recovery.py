"""Reconcile local Xpra exclusions after the owned WSL distro was observed stopped."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.worker_telemetry import _cgroup_populated
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger

_LEAF = re.compile(r"[0-9a-f]{32}\Z")
_WORKER_UNIT = "potbot-scoped-worker@"
_MAX_GROUPS = 4096


def kernel_boot_id() -> UUID:
    try:
        with Path("/proc/sys/kernel/random/boot_id").open(encoding="ascii") as stream:
            identity = UUID(stream.read(64).strip())
        if not identity.int:
            raise ValueError
        return identity
    except (OSError, ValueError):
        raise CapabilityUnavailableError("Cannot verify the managed WSL kernel boot") from None


def require_quiet_worker_scopes(root: Path) -> int:
    """Verify recursive kernel population, including in-flight launcher units."""
    try:
        if root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError
        groups = 0
        # The root belongs to the keeper service. Only the keeper subgroup is
        # exempt, and no process should run directly in the delegated root.
        fd = os.open(root / "cgroup.procs", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            if os.read(fd, 1):
                raise CapabilityUnavailableError("The managed worker cgroup is not quiescent")
        finally:
            os.close(fd)
        for group in root.iterdir():
            mode = group.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise ValueError
            if not stat.S_ISDIR(mode) or group.name == "keeper":
                continue
            groups += 1
            if groups > _MAX_GROUPS or not _LEAF.fullmatch(group.name):
                raise ValueError
            if _cgroup_populated(group):
                raise CapabilityUnavailableError("A managed worker cgroup still has live processes")
        # The privileged launcher/auditor can be alive outside its worker leaf
        # even while the leaf is empty, e.g. between allocation and exec.
        for group in root.parent.iterdir():
            if not group.name.startswith(_WORKER_UNIT):
                continue
            groups += 1
            if groups > _MAX_GROUPS or group.resolve(strict=True) != group or not group.is_dir():
                raise ValueError
            if _cgroup_populated(group):
                raise CapabilityUnavailableError("A scoped worker launcher is still active")
        return groups
    except (OSError, ValueError):
        raise CapabilityUnavailableError("Cannot verify managed worker quiescence") from None


def _retain_receipt(directory: Path, generation: int, data: bytes) -> str:
    """Create a private, durable record; never replace prior evidence."""
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or directory.resolve(strict=True) != directory
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise CapabilityUnavailableError("Xpra recovery evidence directory is not private")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        receipt = f"lease-{generation}-{uuid4().hex}.json"
        output = os.open(
            receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
        )
        with os.fdopen(output, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)
    parent = os.open(directory.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return hashlib.sha256(data).hexdigest()


def recover_stopped_xpra_leases(
    ledger: WorkspaceLeaseLedger,
    workspace: UUID,
    principal: UUID,
    *,
    worker_cgroups: Path,
    distro_was_stopped: bool,
) -> tuple[int, ...]:
    """Run under the guest runtime lock; elapsed time never proves termination."""
    held = ledger.held_xpra_leases(workspace, principal)
    if not held:
        return ()
    boot = kernel_boot_id()
    eligible = [
        row
        for row in held
        if distro_was_stopped or (row.prior_boot_id is not None and row.prior_boot_id != boot)
    ]
    if not eligible:
        return ()
    checked = require_quiet_worker_scopes(worker_cgroups)
    generations = []
    for record in eligible:
        lease, request = record.lease, record.request
        receipt = {
            "schema": "potbot.xpra-lease-recovery/1",
            "workspace_id": str(workspace),
            "principal_id": str(principal),
            "lease_id": lease.lease_id,
            "generation": lease.generation,
            "operation": request.operation,
            "request_sha256": request.fingerprint,
            "image_digest": request.image_digest,
            "previous_state": lease.state,
            "previous_result_sha256": record.prior_result_sha256,
            "previous_expires_ns": lease.expires_ns,
            "observed_at": datetime.now(UTC).isoformat(),
            "current_kernel_boot_id": str(boot),
            "previous_kernel_boot_id": str(record.prior_boot_id) if record.prior_boot_id else None,
            "stop_proof": "owned_wsl_distro_observed_stopped_before_startup"
            if distro_was_stopped
            else "kernel_boot_changed",
            "checked_worker_scopes": checked,
            "audit_outcome": "not_certified",
            "effect_replayed": False,
        }
        data = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
        digest = _retain_receipt(ledger.path.parent / "xpra-lease-recovery", lease.generation, data)
        ledger.reconcile_stopped_xpra(record, evidence_sha256=digest)
        generations.append(lease.generation)
    return tuple(generations)
