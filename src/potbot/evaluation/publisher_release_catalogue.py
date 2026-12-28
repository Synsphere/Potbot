"""Creator-reviewed packaged Home V5 quality evidence.

Package provenance is established by the official release installation (not
by a local JSON import). This exact-profile lookup requires no customer key,
but supplies quality eligibility only; actual observed runtime availability,
permission and dispatch admission are separate. No arbitrary evidence path
or broad synthesis authorization is accepted by the bundled lookup.
"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_ordinary_v5_formal import checked_profile
from potbot.evaluation.home_structured_formal_plan import _source_hashes
from potbot.evaluation.home_structured_state_review import _digest
from potbot.evaluation.offline_model_qualifications import SCHEMA as CATALOGUE_SCHEMA
from potbot.evaluation.offline_model_qualifications import (
    _unique,
    _wilson,
    load_catalogue,
    validate_catalogue,
)

SCHEMA = "potbot.home-v5-creator-release-evidence/1"
EVIDENCE_FILE = "home_v5_creator_release.json"
SPECIALIZATION = "home-ordinary-verified-only-synthesis-v5"
SCOPE = "ordinary-verified-only-synthesis-v5"
_RECORD_FIELDS = {
    "schema",
    "scope",
    "difficulty",
    "source_base_revision",
    "profile",
    "profile_sha256",
    "queue_sha256",
    "original_source_pins",
    "continuation_source_pins",
    "original_source_patch_sha256",
    "continuation_source_patch_sha256",
    "original_archive_sha256",
    "continuation_archive_sha256",
    "custody_sha256",
    "original_independent_audit_sha256",
    "remaining_independent_audit_sha256",
    "aggregate",
    "aggregate_sha256",
    "independent_aggregate_sha256",
    "reviewed_at",
    "mechanism_strata",
    "strata_sensitivity_wilson_lower_95",
}
_AGGREGATE_FIELDS = {
    "schema",
    "original_manifest_sha256",
    "continuation_manifest_sha256",
    "profile_sha256",
    "custody_sha256",
    "prefix_grade_sha256",
    "remaining_grade_sha256",
    "original_source_pins_sha256",
    "continuation_source_pins_sha256",
    "case_count",
    "passed",
    "invalid_evidence_answers",
    "wilson_lower_95",
    "target",
    "strict_threshold_met",
    "grades_sha256",
    "native_receipt_bindings_verified",
    "publisher_release_attested",
    "offline_quality_verified",
    "catalogue_inserted",
    "live_routing_granted",
}


def creator_catalogue_entry(
    record: object, *, verify_installed_sources: bool = True
) -> dict[str, Any]:
    """Reconstruct the sole narrow catalogue row from exact creator evidence."""
    e = fields(record, _RECORD_FIELDS, "creator qualification evidence")
    a = fields(e["aggregate"], _AGGREGATE_FIELDS, "independent aggregate candidate")
    profile = checked_profile(e["profile"])
    for k in _RECORD_FIELDS:
        if k.endswith("_sha256"):
            _digest(e[k])
    for k in _AGGREGATE_FIELDS:
        if k.endswith("_sha256"):
            _digest(a[k])
    for pins in (e["original_source_pins"], e["continuation_source_pins"]):
        require(
            type(pins) is dict
            and bool(pins)
            and all(type(k) is str and k.startswith("potbot.") for k in pins),
            "Invalid exact source pins",
        )
        for value in pins.values():
            _digest(value)
    require(
        e["schema"] == SCHEMA
        and e["scope"] == SCOPE
        and e["difficulty"] == "standard"
        and e["profile_sha256"] == content_hash(profile) == a["profile_sha256"]
        and profile["model_scope"] == SCOPE
        and e["custody_sha256"] == a["custody_sha256"]
        and e["aggregate_sha256"] == content_hash(a)
        and content_hash(e["original_source_pins"]) == a["original_source_pins_sha256"]
        and content_hash(e["continuation_source_pins"]) == a["continuation_source_pins_sha256"]
        and a["schema"] == "potbot.home-v5-publisher-aggregate-candidate/1"
        and type(a["case_count"]) is int
        and a["case_count"] == 110
        and type(e["mechanism_strata"]) is int
        and e["mechanism_strata"] == 55
        and type(e["strata_sensitivity_wilson_lower_95"]) in (int, float)
        and abs(e["strata_sensitivity_wilson_lower_95"] - _wilson(55, 55)) < 1e-9
        and type(a["passed"]) is int
        and a["passed"] == 110
        and type(a["invalid_evidence_answers"]) is int
        and a["invalid_evidence_answers"] == 0
        and type(a["wilson_lower_95"]) in (int, float)
        and abs(a["wilson_lower_95"] - _wilson(110, 110)) < 1e-9
        and a["target"] == 0.95
        and a["strict_threshold_met"] is True
        and a["native_receipt_bindings_verified"] is True
        and all(
            a[k] is False
            for k in (
                "publisher_release_attested",
                "offline_quality_verified",
                "catalogue_inserted",
                "live_routing_granted",
            )
        ),
        "Creator evidence does not meet exact V5 standard qualification",
    )
    if verify_installed_sources:
        require(
            e["continuation_source_pins"] == _source_hashes(),
            "Installed qualified compiler/controller/source pins differ",
        )
    import re
    from datetime import UTC, datetime

    require(
        type(e["source_base_revision"]) is str
        and re.fullmatch("[0-9a-f]{40}", e["source_base_revision"]) is not None,
        "Invalid immutable benchmark base revision",
    )
    stamp = datetime.fromisoformat(e["reviewed_at"])
    require(
        stamp.tzinfo is UTC and stamp.isoformat() == e["reviewed_at"], "Invalid reviewer UTC stamp"
    )
    target = {"revision": e["source_base_revision"], "profile": profile}
    native = profile["base_native_profile"]
    row = {
        "model": native["model"]["id"],
        "artifact": {
            "kind": "declared_runtime",
            "sha256": content_hash(target),
            "revision": target["revision"],
        },
        "role": "synthesis",
        "specialization": SPECIALIZATION,
        "difficulty": "standard",
        "scope": "Verified supplied-data central answer slot V5; exact native profile; no free-text, tools or external action",
        "qualification_status": "offline_qualified",
        "case_count": 110,
        "passed": 110,
        "wilson_lower_95": a["wilson_lower_95"],
        "target": 0.95,
        "suite_sha256": e["queue_sha256"],
        "evidence_sha256": content_hash(e),
        "runtime": {"target": target, "model_scope": SCOPE},
        "limitations": [
            "Creator-reviewed exact scope only; official package provenance establishes publisher authenticity",
            "Only exact verified weights, runtime, device, generation, compiler and controller; different configuration requires separate evidence",
            "Availability, resource placement, dispatch authority, free-text and external actions are not qualified by this evidence",
            "Case-level fixed horizon meets 95%; 55 paired mechanism strata sensitivity is lower and not a broader independence claim",
        ],
        "source_sha256": e["continuation_source_pins"],
        "recorded": stamp.date().isoformat(),
    }
    validate_catalogue({"schema": CATALOGUE_SCHEMA, "entries": [row]})
    return row


def load_bundled_creator_quality() -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Read installed package only, not a caller-selected catalogue or trust key."""
    resource = files("potbot.evaluation").joinpath(EVIDENCE_FILE)
    if not resource.is_file():
        return None
    with resource.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    require(len(raw) <= 1024 * 1024, "Bounded creator evidence exceeded")
    record = json.loads(raw, object_pairs_hook=_unique)
    row = creator_catalogue_entry(record)
    matching = [x for x in load_catalogue() if x["specialization"] == SPECIALIZATION]
    require(
        len(matching) == 1 and canonical_json(matching[0]) == canonical_json(row),
        "Packaged creator evidence and catalogue disagree",
    )
    return record, row


def exact_profile_quality(
    observed_profile: object, *, model_scope: str, difficulty: str
) -> dict[str, Any] | None:
    """Host-only quality lookup: independently observe profile before calling.

    The returned eligibility is exact model quality, not a permission or an
    attestation that this host actually has a live model. Caller must separately
    establish observed profile provenance/availability and dispatch authorization.
    """
    if model_scope != SCOPE or difficulty != "standard":
        return None
    loaded = load_bundled_creator_quality()
    if loaded is None:
        return None
    record, row = loaded
    try:
        observed = canonical_json(checked_profile(observed_profile))
    except (InvalidInputError, ValueError, TypeError):
        return None
    if observed != canonical_json(record["profile"]):
        return None
    return {
        "quality_eligible": True,
        "basis": "bundled_creator_reviewed_offline_qualification",
        "model_scope": SCOPE,
        "difficulty": "standard",
        "profile_sha256": record["profile_sha256"],
        "evidence_sha256": row["evidence_sha256"],
        "case_count": 110,
        "passed": 110,
        "wilson_lower_95": row["wilson_lower_95"],
        "operator_qualification_required": False,
        "availability_checked": False,
        "live_admission_granted": False,
        "external_action_authority_granted": False,
    }
