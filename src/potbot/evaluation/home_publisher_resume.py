"""Explicit after-stop creator recovery; no claim of original stop signature."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_structured_state_review import _digest

CUSTODY = "potbot.home-v5-after-stop-custody/1"
SEGMENT = "potbot.home-v5-publisher-segment/1"
POLICY = "no_conservative_memory_floors"
MANIFEST = "potbot.home-ordinary-verified-v5-predispatch-manifest/1"
CUSTODY_HASHES = {
    "original_manifest_sha256",
    "original_wires_sha256",
    "profile_sha256",
    "archive_sha256",
    "archive_members_sha256",
    "original_trust_sha256",
    "original_observer_attestation_sha256",
    "original_freeze_sha256",
    "original_runtime_proofs_sha256",
    "original_cold_baseline_sha256",
    "original_claim_sha256",
    "original_stop_sha256",
    "original_owner_cleanup_sha256",
    "original_journal_sha256",
    "signed_receipts_sha256",
    "audit_provenance_sha256",
}
CUSTODY_FLAGS = {
    "cleanup_verified",
    "original_source_pins_verified",
    "complete_directory_verified",
    "exact_raw_native_prefix_verified",
}
SEGMENT_FIELDS = {
    "schema",
    "original_manifest_sha256",
    "original_wires_sha256",
    "original_profile_sha256",
    "original_plan_sha256",
    "original_source_pins_sha256",
    "custody_sha256",
    "start",
    "end",
    "completed_ids_sha256",
    "next_case_id",
    "resource_policy",
}


def segment_range(manifest: dict[str, Any]) -> tuple[int, int]:
    if "publisher_segment" not in manifest:
        return 0, 110
    item = fields(manifest["publisher_segment"], SEGMENT_FIELDS, "publisher segment")
    require(
        manifest.get("schema") == MANIFEST
        and item["schema"] == SEGMENT
        and item["resource_policy"] == POLICY
        and type(item["start"]) is int
        and 0 < item["start"] < 110
        and item["end"] == 110
        and "publisher_cold_gpu_floor_mib" not in manifest,
        "Invalid exact continuation segment",
    )
    for k in SEGMENT_FIELDS - {"schema", "start", "end", "next_case_id", "resource_policy"}:
        _digest(item[k])
    require(
        item["original_profile_sha256"] == manifest["profile_sha256"]
        and item["original_plan_sha256"] == content_hash(manifest["plan"])
        and item["completed_ids_sha256"]
        == content_hash([p["draft_id"] for p in manifest["plan"][: item["start"]]])
        and item["next_case_id"] == manifest["plan"][item["start"]]["draft_id"],
        "Continuation original profile/plan/IDs differ",
    )
    return item["start"], 110


def make_segment(
    original: dict[str, Any], wires: object, custody: object, expected_custody_sha256: str
) -> dict[str, Any]:
    c = fields(
        custody,
        CUSTODY_HASHES
        | CUSTODY_FLAGS
        | {
            "schema",
            "original_stop_signed",
            "prefix_start",
            "prefix_end",
            "completed_ids",
            "next_case_id",
            "unmatched_count",
            "extra_dispatch_count",
            "audited_at",
        },
        "independent after-stop custody",
    )
    for k in CUSTODY_HASHES:
        _digest(c[k])
    require(
        c["schema"] == CUSTODY
        and content_hash(c) == _digest(expected_custody_sha256)
        and c["original_stop_signed"] is False
        and all(c[k] is True for k in CUSTODY_FLAGS)
        and c["unmatched_count"] == 0
        and c["extra_dispatch_count"] == 0
        and type(c["unmatched_count"]) is int
        and type(c["extra_dispatch_count"]) is int
        and type(c["prefix_start"]) is int
        and c["prefix_start"] == 0
        and type(c["prefix_end"]) is int
        and 0 < c["prefix_end"] < 110,
        "No exact independent legacy custody recovery proof",
    )
    stamp = datetime.fromisoformat(c["audited_at"])
    require(
        stamp.tzinfo is UTC and stamp.isoformat() == c["audited_at"] and stamp <= datetime.now(UTC),
        "Invalid independent audit chronology",
    )
    require(
        type(original) is dict
        and original.get("schema") == MANIFEST
        and "publisher_segment" not in original
        and content_hash(original) == c["original_manifest_sha256"]
        and original["profile_sha256"] == c["profile_sha256"]
        and type(wires) is list
        and len(wires) == len(original["plan"]) == 110
        and content_hash(wires) == c["original_wires_sha256"],
        "Original immutable cohort or wires differ",
    )
    start = c["prefix_end"]
    ids = [p["draft_id"] for p in original["plan"]]
    require(
        len(set(ids)) == 110
        and c["completed_ids"] == ids[:start]
        and c["next_case_id"] == ids[start],
        "Noncontiguous prior case IDs",
    )
    # Public exact wire hashes; no case output or reference is present.
    import hashlib

    for case, wire in zip(original["plan"], wires, strict=True):
        require(
            type(wire) is dict
            and set(wire) == {"draft_id", "wire_json"}
            and wire["draft_id"] == case["draft_id"]
            and hashlib.sha256(wire["wire_json"].encode()).hexdigest() == case["wire_sha256"],
            "Original wire mismatch",
        )
    return {
        "schema": SEGMENT,
        "original_manifest_sha256": content_hash(original),
        "original_wires_sha256": content_hash(wires),
        "original_profile_sha256": original["profile_sha256"],
        "original_plan_sha256": content_hash(original["plan"]),
        "original_source_pins_sha256": content_hash(original["source_sha256"]),
        "custody_sha256": content_hash(c),
        "start": start,
        "end": 110,
        "completed_ids_sha256": content_hash(ids[:start]),
        "next_case_id": ids[start],
        "resource_policy": POLICY,
    }


def validate_continuation(
    manifest: dict[str, Any],
    wires: list[dict[str, Any]],
    original: object,
    custody: object,
    expected_custody_sha256: str,
) -> tuple[int, int]:
    segment = make_segment(original, wires, custody, expected_custody_sha256)
    require(
        canonical_json(manifest["publisher_segment"]) == canonical_json(segment),
        "Continuation segment differs from independent custody",
    )
    require(
        all(
            manifest[k] == original[k]
            for k in (
                "profile",
                "profile_sha256",
                "plan",
                "queue_sha256",
                "sealed_key_sha256",
                "mapping_sha256",
                "reference_sha256",
                "validation_sha256",
                "adapter_audit_sha256",
                "validation_counts",
                "suite",
                "difficulty",
                "horizon",
                "target_bps",
            )
        )
        and manifest["run_nonce"] != original["run_nonce"],
        "Continuation altered immutable source/profile/cohort or reused nonce",
    )
    return segment_range(manifest)


def aggregate_verified_grades(
    original: dict[str, Any],
    continuation: dict[str, Any],
    wires: list[dict[str, Any]],
    custody: dict[str, Any],
    custody_sha256: str,
    prefix: dict[str, Any],
    prefix_sha256: str,
    remaining: dict[str, Any],
    remaining_sha256: str,
) -> dict[str, Any]:
    """Combine separately raw-verified, privately graded, pinned artifacts only.

    The distinct historical source and continuation source pins are not
    interchangeable. This function checks their exact shared original cohort,
    discovered interval, complete independent grade commitments, and case list;
    it never accepts an unbound score or signs a release.
    """
    from potbot.evaluation.agentic_model_bench import _wilson_lower

    start, end = validate_continuation(continuation, wires, original, custody, custody_sha256)
    require(
        content_hash(prefix) == _digest(prefix_sha256)
        and content_hash(remaining) == _digest(remaining_sha256)
        and prefix.get("schema") == "potbot.home-v5-native-prefix-grade/1"
        and prefix.get("start") == 0
        and prefix.get("end") == start
        and prefix.get("original_manifest_sha256") == content_hash(original)
        and prefix.get("profile_sha256") == original["profile_sha256"]
        and prefix.get("journal_sha256") == custody["original_journal_sha256"]
        and prefix.get("signed_receipts_sha256") == custody["signed_receipts_sha256"]
        and remaining.get("schema") == "potbot.home-v5-publisher-segment-grade/1"
        and remaining.get("manifest_sha256") == content_hash(continuation)
        and remaining.get("original_manifest_sha256") == content_hash(original)
        and remaining.get("profile_sha256") == original["profile_sha256"]
        and remaining.get("custody_sha256") == custody_sha256
        and remaining.get("start") == start
        and remaining.get("end") == end
        and remaining.get("native_receipt_bindings_verified") is True,
        "Independent grade or exact cohort bindings differ",
    )
    _digest(prefix["original_audit_sha256"])
    _digest(remaining["journal_sha256"])
    _digest(remaining["run_end_sha256"])
    rows = []
    for packet, left, right in ((prefix, 0, start), (remaining, start, end)):
        group = packet.get("grade_rows")
        require(type(group) is list and len(group) == right - left, "Missing exact case grades")
        hashes = []
        for i, row in enumerate(group, start=left):
            item = fields(
                row, {"index", "draft_id", "grade", "signed_receipt_sha256"}, "exact case grade"
            )
            require(
                type(item["index"]) is int
                and item["index"] == i
                and item["draft_id"] == original["plan"][i]["draft_id"]
                and item["grade"]
                in ("objective_exact_pass", "reject_structure_or_state", "reject_central_fact"),
                "Unknown/repeated/malformed case grade",
            )
            hashes.append(_digest(item["signed_receipt_sha256"]))
            rows.append(item)
        require(
            content_hash(hashes) == packet["signed_receipts_sha256"],
            "Signed receipt grade bindings differ",
        )
    require(
        len(rows) == 110
        and len({x["draft_id"] for x in rows}) == 110
        and len({x["signed_receipt_sha256"] for x in rows}) == 110,
        "Incomplete or repeated aggregate evidence",
    )
    passed = sum(x["grade"] == "objective_exact_pass" for x in rows)
    invalid = 110 - passed
    lower = _wilson_lower(passed, 110)
    met = lower >= 0.95 and invalid == 0
    return {
        "schema": "potbot.home-v5-publisher-aggregate-candidate/1",
        "original_manifest_sha256": content_hash(original),
        "continuation_manifest_sha256": content_hash(continuation),
        "profile_sha256": original["profile_sha256"],
        "custody_sha256": custody_sha256,
        "prefix_grade_sha256": prefix_sha256,
        "remaining_grade_sha256": remaining_sha256,
        "original_source_pins_sha256": content_hash(original["source_sha256"]),
        "continuation_source_pins_sha256": content_hash(continuation["source_sha256"]),
        "case_count": 110,
        "passed": passed,
        "invalid_evidence_answers": invalid,
        "wilson_lower_95": lower,
        "target": 0.95,
        "strict_threshold_met": met,
        "grades_sha256": content_hash(rows),
        "native_receipt_bindings_verified": True,
        "publisher_release_attested": False,
        "offline_quality_verified": False,
        "catalogue_inserted": False,
        "live_routing_granted": False,
    }
