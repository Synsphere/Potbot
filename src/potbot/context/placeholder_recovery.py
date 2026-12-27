"""Host-only cold-stop reconciliation for exact completed context placeholders.

Only the bounded create-only agent.context.placeholders operation is covered.
Never delete or repair content, infer an arbitrary lease outcome, or reconcile
a live writer. The managed runtime exclusion must already be held.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from potbot.context.model import ROLES
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.workspace_concurrency import AccessRequest, AccessResource, WorkspaceLeaseLedger
from potbot.tools.xpra_lease_recovery import (
    _retain_receipt,
    kernel_boot_id,
    require_quiet_worker_scopes,
)


def _verified_placeholders(home: Path, directory: str) -> dict:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", directory):
        raise ScopeDeniedError("Registered placeholder directory invalid")
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    sub = -1
    try:
        sub = os.open(
            directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd
        )
        info = os.fstat(sub)
        if info.st_uid != os.geteuid():
            raise ScopeDeniedError("Registered placeholder directory owner differs")
        files = []
        for role in ROLES:
            f = os.stat(role, dir_fd=sub, follow_symlinks=False)
            if (
                not stat.S_ISREG(f.st_mode)
                or f.st_uid != os.geteuid()
                or f.st_size != 0
                or f.st_nlink != 1
                or stat.S_IMODE(f.st_mode) != 0o444
            ):
                raise ScopeDeniedError("Context placeholder postcondition not verified")
            files.append(
                {
                    "role": role,
                    "device": f.st_dev,
                    "inode": f.st_ino,
                    "size": f.st_size,
                    "mode": "0444",
                    "links": f.st_nlink,
                }
            )
        after = os.stat(directory, dir_fd=fd, follow_symlinks=False)
        if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):
            raise StateMismatchError("Registered placeholder directory changed")
        return {"directory": directory, "device": info.st_dev, "inode": info.st_ino, "files": files}
    finally:
        if sub >= 0:
            os.close(sub)
        os.close(fd)


def recover_stopped_context_placeholders(
    ledger: WorkspaceLeaseLedger,
    workspace: UUID,
    *,
    worker_cgroups: Path,
    distro_was_stopped: bool,
    exact_generation: int | None = None,
    exact_agent: UUID | None = None,
) -> tuple[int, ...]:
    if distro_was_stopped is not True:
        return ()
    if (exact_generation is None) != (exact_agent is None):
        raise ScopeDeniedError("Exact context recovery requires generation and agent")
    now = time.time_ns()
    with ledger._connect() as db:
        rows = db.execute(
            "SELECT * FROM leases WHERE workspace_id=? AND operation='agent.context.placeholders' AND state IN ('active','indeterminate') AND expires_ns<=? ORDER BY generation",
            (str(workspace), now),
        ).fetchall()
    if exact_generation is not None:
        rows = [
            x
            for x in rows
            if x["generation"] == exact_generation and x["actor_id"] == str(exact_agent)
        ]
        if len(rows) != 1:
            raise StateMismatchError("Exact expired context operation unavailable")
    if not rows:
        return ()
    checked = require_quiet_worker_scopes(worker_cgroups)
    recovered = []
    for row in rows:
        actor = UUID(row["actor_id"])
        request = AccessRequest(
            workspace,
            actor,
            "agent.context.placeholders",
            row["idempotency_key"],
            "unknown",
            (AccessResource("workspace", "*", "write"),),
            row["image_digest"],
        )
        if request.fingerprint != row["request_hash"] or json.loads(row["resources"]) != [
            r.to_dict() for r in request.resources
        ]:
            raise ScopeDeniedError("Unexpected context placeholder lease resource scope")
        with ledger._connect() as db:
            registered = db.execute(
                "SELECT directory,revision FROM agent_homes WHERE workspace_id=? AND agent_id=?",
                (str(workspace), str(actor)),
            ).fetchone()
        if registered is None:
            raise ScopeDeniedError("Context placeholder lease has no registered home")
        verified = _verified_placeholders(ledger.home, registered["directory"])
        receipt = {
            "schema": "potbot.context-placeholder-cold-recovery/v1",
            "workspace": str(workspace),
            "agent": str(actor),
            "generation": row["generation"],
            "operation": request.operation,
            "request_sha256": request.fingerprint,
            "image_digest": request.image_digest,
            "previous_state": row["state"],
            "previous_expiry_ns": row["expires_ns"],
            "registered_revision": registered["revision"],
            "verified_postcondition": verified,
            "kernel_boot_id": str(kernel_boot_id()),
            "stop_proof": "owned_wsl_distro_observed_stopped_before_recovery",
            "checked_worker_scopes": checked,
            "observed_at": datetime.now(UTC).isoformat(),
            "effect_replayed": False,
            "content_read": False,
        }
        # Retain independent exact metadata evidence before changing the one
        # expired operation's fence. CAS binds state, generation, token,
        # request, expiry AND prior result; no other row is changed.
        evidence = _retain_receipt(
            ledger.path.parent / "context-placeholder-recovery",
            row["generation"],
            (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode("utf8"),
        )
        require_quiet_worker_scopes(worker_cgroups)
        if _verified_placeholders(ledger.home, registered["directory"]) != verified:
            raise StateMismatchError("Context placeholders changed before settlement")
        with ledger._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                "UPDATE leases SET state='reconciled',result_sha256=? WHERE workspace_id=? AND actor_id=? AND lease_id=? AND generation=? AND token=? AND operation='agent.context.placeholders' AND state=? AND request_hash=? AND expires_ns=? AND result_sha256 IS ?",
                (
                    evidence,
                    str(workspace),
                    str(actor),
                    row["lease_id"],
                    row["generation"],
                    row["token"],
                    row["state"],
                    row["request_hash"],
                    row["expires_ns"],
                    row["result_sha256"],
                ),
            ).rowcount
            if changed != 1:
                raise StateMismatchError("Exact context placeholder recovery CAS did not match")
        recovered.append(row["generation"])
    return tuple(recovered)
