"""Read-only operator planning for an immutable workspace image change.

This observes the controller-private ledger and proposed image identities.
It never initializes or expires a lease, reserves capacity, verifies an image
signature, downloads an image, writes a selection, grants capabilities, or
authorizes a restart. A fresh operator decision and the existing qualification
and revision-CAS admission are still required.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.sandbox_image_selection import ImageSelection, installed_selection
from potbot.tools.operator_cli import OperatorPaths, parse_manifest

GIB = 1024**3
HOST_RESERVE_BYTES = 3 * GIB


def observe_transition(
    paths: OperatorPaths,
    current: ImageSelection,
    target: ImageSelection,
    *,
    compressed_bytes: int,
    host_free_bytes: int,
    active_jobs: int,
    grant_revision_count: int,
) -> dict[str, Any]:
    """Report migration blockers; supplied disk/job observations are advisory."""
    numbers = (compressed_bytes, host_free_bytes, active_jobs, grant_revision_count)
    if any(type(value) is not int or value < 0 for value in numbers) or compressed_bytes == 0:
        raise InvalidInputError("Image planning requires explicit non-negative measured counts.")
    if target.image_digest is None or current.image_digest is None:
        raise ScopeDeniedError("Retain explicit current and proposed immutable image selections.")
    ledger = paths.controller_ledger
    if (
        not ledger.is_absolute()
        or ledger.is_symlink()
        or ledger.resolve(strict=True) != ledger
        or not ledger.is_file()
        or ledger.is_relative_to(paths.home)
    ):
        raise ScopeDeniedError("Image planning requires the existing private controller ledger.")
    # Do not construct WorkspaceLeaseLedger (constructor initializes it) and
    # do not call active() (that expires rows). An expired active lease is still
    # conservatively held until the real reconciliation path proves its outcome.
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT digest,build_commit,platform,revision,qualification_sha256,rootfs_path "
            "FROM workspace_image_pins WHERE workspace_id=?",
            (str(paths.workspace_id),),
        ).fetchone()
        held = connection.execute(
            "SELECT state,CASE WHEN operation='xpra.apps' THEN 'xpra' ELSE 'other' END "
            "AS kind,count(*) AS total FROM leases WHERE workspace_id=? "
            "AND state IN ('active','indeterminate') GROUP BY state,kind",
            (str(paths.workspace_id),),
        ).fetchall()
    counts = {"active": 0, "indeterminate": 0}
    lease_kinds = {kind: {"active": 0, "indeterminate": 0} for kind in ("xpra", "other")}
    for item in held:
        counts[item["state"]] += item["total"]
        lease_kinds[item["kind"]][item["state"]] = item["total"]
    recovery_paths = []
    if active_jobs:
        recovery_paths.append("wait_for_or_reconcile_workspace_jobs")
    if any(lease_kinds["xpra"].values()):
        recovery_paths.append("verified_owned_potbot_stop_then_start_for_xpra_recovery")
    if any(lease_kinds["other"].values()):
        recovery_paths.append("trusted_operator_review_non_xpra_lease_outcomes")
    old_rootfs = None if row is None else Path(row["rootfs_path"])
    old_pin_verified = (
        row is not None
        and row["digest"] == current.image_digest == paths.image_digest
        and row["build_commit"] == current.source_commit
        and row["qualification_sha256"] == paths.qualification_sha256
        and row["platform"] == "linux/amd64"
        and type(row["revision"]) is int
        and row["revision"] > 0
        and old_rootfs == paths.rootfs
        and old_rootfs.is_dir()
        and not old_rootfs.is_symlink()
        and old_rootfs.resolve(strict=True) == old_rootfs
    )
    # This is a conservative *planning estimate*, not a proof of decompressed
    # image size or sufficient storage. Use host VHD backing drive, not the
    # virtual Linux filesystem's misleading capacity; no cleanup is implied.
    estimated_staging_bytes = max(2 * GIB, 4 * compressed_bytes)
    minimum_free_bytes = estimated_staging_bytes + HOST_RESERVE_BYTES
    blockers = []
    if not old_pin_verified:
        blockers.append("current_image_pin_mismatch_or_unavailable")
    if counts["active"] or counts["indeterminate"] or active_jobs:
        blockers.append("workspace_jobs_or_leases_held")
    if host_free_bytes < minimum_free_bytes:
        blockers.append("host_backing_disk_below_conservative_reserve")
    result = {
        "schema": "potbot.workspace-image-transition-plan/1",
        "status": "blocked" if blockers else "requires_operator_staging_decision",
        "existing_identity_verified": old_pin_verified,
        "current_digest": current.image_digest,
        "current_source_commit": current.source_commit,
        "current_variant": current.variant,
        "current_pin_revision": row["revision"] if row is not None else None,
        "target_digest": target.image_digest,
        "target_source_commit": target.source_commit,
        "target_variant": target.variant,
        "expected_target_signer": target.signer,
        "image_change_required": current.image_digest != target.image_digest,
        "held_lease_counts": counts,
        "held_lease_kinds": lease_kinds,
        "lease_recovery_paths": recovery_paths,
        "lease_recovery_authorized": False,
        "observed_active_jobs": active_jobs,
        "existing_grant_revision_count": grant_revision_count,
        "storage": {
            "compressed_bytes": compressed_bytes,
            "estimated_staging_bytes": estimated_staging_bytes,
            "host_reserve_bytes": HOST_RESERVE_BYTES,
            "minimum_free_bytes": minimum_free_bytes,
            "observed_host_free_bytes": host_free_bytes,
            "estimated_headroom_bytes": host_free_bytes - minimum_free_bytes,
            "actual_unpacked_size_verified": False,
        },
        "blockers": blockers,
        "one_image_per_workspace": True,
        "rollback": "retain original rootfs and immutable selection; use the existing qualified image revision CAS after all held leases are resolved",
        "required_gates": [
            "explicit operator staging and image transition approval",
            "verify exact published signature and digest independently",
            "measure actual extraction capacity and qualify candidate without deleting current rootfs",
            "fresh queue and lease reconciliation, then existing image revision CAS",
            "review exact native Cog profile and requalify affected grant installation identities; no automatic grant transfer",
            "supported owned-service restart and health/receipt readback",
        ],
        "activation_authorized": False,
        "qualification_verified": False,
        "changed_live_state": False,
    }
    if not blockers and not result["image_change_required"]:
        result["status"] = "same_image_no_migration"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--target-variant", required=True)
    parser.add_argument("--target-source", required=True)
    parser.add_argument("--target-digest", required=True)
    parser.add_argument("--compressed-bytes", required=True, type=int)
    parser.add_argument("--host-free-bytes", required=True, type=int)
    parser.add_argument("--active-jobs", required=True, type=int)
    parser.add_argument("--grant-revisions", required=True, type=int)
    args = parser.parse_args()
    paths = parse_manifest(args.manifest)
    # For a planned transition the current selection must already be explicitly
    # pinned. Do not invent a fallback source revision.
    current = installed_selection(paths.workspace_id, args.target_source)
    target = ImageSelection(args.target_variant, args.target_source, args.target_digest)
    print(
        json.dumps(
            observe_transition(
                paths,
                current,
                target,
                compressed_bytes=args.compressed_bytes,
                host_free_bytes=args.host_free_bytes,
                active_jobs=args.active_jobs,
                grant_revision_count=args.grant_revisions,
            ),
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
