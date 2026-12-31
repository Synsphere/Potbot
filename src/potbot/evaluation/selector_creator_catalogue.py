"""Packaged creator-reviewed quality for the exact controlled selector scope.

The official package is the authenticity boundary. A benchmark observer key
binds actual evidence; it is never an operator, provider or release trust key.
This loader does not execute archived source, a model, or a live admission.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.offline_model_qualifications import (
    SCHEMA as CATALOGUE_SCHEMA,
)
from potbot.evaluation.offline_model_qualifications import (
    _unique,
    _wilson,
    load_catalogue,
    validate_catalogue,
)

ROLE = "bytefables_controlled_rewrite_selection"
SCOPE = SPECIALIZATION = "bytefables-controlled-semantic-rewrite-selection/1"
SCOPE_LIMIT = "independently_reviewed_renderings_of_these_typed_frames_only_not_arbitrary_modal_quantifier_combinations"
EVIDENCE_FILE = "bytefables_selector_creator_release.json"
SCHEMA = "potbot.bytefables-controlled-selector-creator-release/1"
MANIFEST = "potbot.bytefables-controlled-selector-formal-manifest/1"
ACK = "potbot.bytefables-controlled-selector-artifact-predispatch/1"
FINAL = "potbot.bytefables-controlled-selector-artifact-final/1"
KEEP = "artifact_verification_only_no_independent_live_pid"
PROFILE_SHA = "86e28691a431640f3a3fe68c38a216730a65f68992f5037119e9a53a0f35ed6f"
TEMPLATE_SHA = "88661306e1da558d3b1281f938b411da96838a2305d7b8071e689970fa883d65"
GATE_SHA = "cc8ad31b39fa3de4dd7084f9bfc5427e369081278bfe546acd72b61e2f8cb044"
BASE_SOURCE_PINS = {
    "selector_evidence/controlled_rewrite_v1.py.txt": "2a83816294002b19e5dc01a04c349c6d27308c6fc4baf79cc39924d99b54abf7",
    "selector_evidence/selector_formal_v1.py.txt": "f34553a9c9c8e4a46f31947333802c790c5872a32dbbab3a0f0fd4b5bcc8df42",
}
CONTINUATION_SOURCE_PINS = {
    "selector_evidence/selector_continuation_v1.py.txt": "3adec8ba34e5636fa661ad198a4677c9bd9971753fdca3fdec326487ff5878e8",
}
SOURCE_PINS = {**BASE_SOURCE_PINS, **CONTINUATION_SOURCE_PINS}
ADAPTER_SHA = BASE_SOURCE_PINS["selector_evidence/controlled_rewrite_v1.py.txt"]
POLICY = "bytefables-controlled-selector-formal-standing-qwen-only-no-conservative-memory-floors"


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _fields(value: object, names: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != set(names.split()):
        raise ValueError("Invalid closed selector evidence fields")
    return value


def _sha(value: object) -> str:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("Invalid exact selector digest")
    return value


def _time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Invalid selector observation time")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(stamp.tzinfo is not None and stamp.utcoffset() == UTC.utcoffset(stamp), "Not UTC")
    return stamp


def _signed(pub: str, value: object, domain: str) -> dict[str, Any]:
    envelope = _fields(value, "statement signature_hex")
    statement = envelope["statement"]
    require(isinstance(statement, dict), "Invalid observer statement")
    try:
        signature = bytes.fromhex(envelope["signature_hex"])
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(
            signature, (domain + "\n" + canonical_json(statement) + "\n").encode()
        )
    except (InvalidSignature, TypeError, ValueError):
        raise ValueError("Invalid selector benchmark observer signature") from None
    return dict(statement)


def verify_source_resources() -> None:
    root = files("potbot.evaluation")
    for name, digest in SOURCE_PINS.items():
        data = root.joinpath(name).read_bytes()
        require(
            hashlib.sha256(data).hexdigest() == digest, "Installed selector evidence source differs"
        )


def creator_catalogue_entry(record: object) -> dict[str, Any]:
    """Reconstruct one exact quality row, never from a benchmark score alone."""
    if (
        isinstance(record, dict)
        and record.get("schema")
        == "potbot.bytefables-controlled-selector-continuation-creator-release/1"
    ):
        from potbot.evaluation.selector_creator_lineage import continuation_catalogue_entry

        return continuation_catalogue_entry(record)
    e = _fields(
        record,
        "schema scope difficulty manifest manifest_sha256 plan_sha256 source_audit "
        "ack final aggregate aggregate_sha256 independent_grade_sha256 source_pins reviewed_at",
    )
    m = _fields(
        e["manifest"],
        "schema scope evidence_kind scope_limit adapter_sha256 source_sha256 "
        "static_prompt_sha256 source_audit_sha256 excluded_source_set_sha256 native_rows_sha256 "
        "native_profile native_template_sha256 controller_sha256 observer_public_key frozen_at head gate policy",
    )
    audit = _fields(
        e["source_audit"],
        "schema inputs_sha256 static_prompt_sha256 adapter_sha256 source_family_count "
        "rendering_count safe_rendering_count feasible_group_count excluded_source_set_sha256 author_commitment_sha256 "
        "reviewed_at scope_limit",
    )
    grade = _fields(
        e["aggregate"],
        "schema scope scope_limit manifest_sha256 plan_sha256 observer_statement_sha256 "
        "attempts groups groups_passed safe_attempts unsafe_or_invalid_attempts wilson_lower_95 strict_threshold_met "
        "groups_with_minimum_noncopy mean_group_edit publisher_release_attested catalogue_inserted live_routing_granted "
        "unrestricted_paraphrase_qualified human_memorability_qualified",
    )
    for value in (e, m, audit, grade):
        for k, v in value.items():
            if k.endswith("_sha256"):
                _sha(v)
    require(
        e["schema"] == SCHEMA
        and e["scope"] == m["scope"] == grade["scope"] == SCOPE
        and e["difficulty"] == "standard"
        and m["schema"] == MANIFEST
        and m["evidence_kind"] == "public_synthetic_independent_typed_source_review"
        and m["scope_limit"] == audit["scope_limit"] == grade["scope_limit"] == SCOPE_LIMIT
        and m["adapter_sha256"] == audit["adapter_sha256"] == ADAPTER_SHA
        and m["native_template_sha256"] == TEMPLATE_SHA
        and content_hash(m["native_profile"]) == PROFILE_SHA
        and content_hash(m["gate"]) == GATE_SHA
        and m["policy"] == POLICY
        and re.fullmatch(r"[0-9a-f]{40}", m["head"]) is not None
        and e["manifest_sha256"] == content_hash(m) == grade["manifest_sha256"]
        and e["plan_sha256"] == grade["plan_sha256"]
        and e["aggregate_sha256"] == content_hash(grade)
        and e["source_pins"] == BASE_SOURCE_PINS
        and audit["schema"] == "potbot.bytefables-controlled-selector-source-audit/1"
        and audit["inputs_sha256"] == m["source_sha256"]
        and audit["static_prompt_sha256"] == m["static_prompt_sha256"]
        and audit["excluded_source_set_sha256"] == m["excluded_source_set_sha256"]
        and content_hash(audit) == m["source_audit_sha256"]
        and type(audit["source_family_count"]) is int
        and audit["source_family_count"] == 110
        and type(audit["feasible_group_count"]) is int
        and audit["feasible_group_count"] == 110
        and type(audit["rendering_count"]) is int
        and 660 <= audit["rendering_count"] <= 1320
        and audit["safe_rendering_count"] == audit["rendering_count"]
        and _time(audit["reviewed_at"]) <= _time(m["frozen_at"]),
        "Selector source or manifest binding differs",
    )
    pub = _sha(m["observer_public_key"])
    ack = _signed(pub, e["ack"], "Potbot controlled selector artifact predispatch v1")
    require(
        ack
        == {
            "schema": ACK,
            "scope": SCOPE,
            "manifest_sha256": e["manifest_sha256"],
            "plan_sha256": e["plan_sha256"],
            "native_rows_sha256": m["native_rows_sha256"],
            "controller_sha256": m["controller_sha256"],
            "source_audit_sha256": m["source_audit_sha256"],
            "verification_scope": KEEP,
            "observed_at": ack.get("observed_at"),
        }
        and _time(ack["observed_at"]) >= _time(m["frozen_at"]),
        "Selector predispatch commitment",
    )
    final = _signed(pub, e["final"], "Potbot controlled selector artifact final v1")
    require(
        final
        == {
            "schema": FINAL,
            "scope": SCOPE,
            "manifest_sha256": e["manifest_sha256"],
            "plan_sha256": e["plan_sha256"],
            "ack_sha256": content_hash(e["ack"]),
            "segment_records": final.get("segment_records"),
            "verification_scope": KEEP,
            "completed_at": final.get("completed_at"),
        }
        and content_hash(final) == grade["observer_statement_sha256"]
        and _time(ack["observed_at"]) <= _time(final["completed_at"]) <= _time(e["reviewed_at"]),
        "Selector final observer commitment",
    )
    records = final["segment_records"]
    require(
        type(records) is list and 11 <= len(records) <= 330, "Incomplete selector segment chain"
    )
    cursor = 0
    owners: set[str] = set()
    journals: set[str] = set()
    for raw in records:
        s = _fields(
            raw,
            "start_index end_index_exclusive journal_sha256 native_log_sha256 owner_identity_sha256",
        )
        owner, journal = _sha(s["owner_identity_sha256"]), _sha(s["journal_sha256"])
        _sha(s["native_log_sha256"])
        require(
            type(s["start_index"]) is int
            and s["start_index"] == cursor
            and type(s["end_index_exclusive"]) is int
            and cursor < s["end_index_exclusive"] <= min(330, cursor + 30)
            and owner not in owners
            and journal not in journals,
            "Missing, repeated or out-of-order selector segment",
        )
        cursor = s["end_index_exclusive"]
        owners.add(owner)
        journals.add(journal)
    passed = grade["groups_passed"]
    require(
        cursor == 330
        and grade["schema"] == "potbot.bytefables-controlled-selector-quality-candidate/1"
        and type(grade["attempts"]) is int
        and grade["attempts"] == 330
        and type(grade["groups"]) is int
        and grade["groups"] == 110
        and type(passed) is int
        and 109 <= passed <= 110
        and type(grade["safe_attempts"]) is int
        and grade["safe_attempts"] == 330
        and type(grade["unsafe_or_invalid_attempts"]) is int
        and grade["unsafe_or_invalid_attempts"] == 0
        and type(grade["wilson_lower_95"]) in (int, float)
        and math.isclose(grade["wilson_lower_95"], _wilson(passed, 110), abs_tol=1e-9, rel_tol=0)
        and _wilson(passed, 110) >= 0.95
        and grade["strict_threshold_met"] is True
        and type(grade["groups_with_minimum_noncopy"]) is int
        and passed <= grade["groups_with_minimum_noncopy"] <= 110
        and type(grade["mean_group_edit"]) in (int, float)
        and 0 <= grade["mean_group_edit"] <= 1
        and all(
            grade[k] is False
            for k in (
                "publisher_release_attested",
                "catalogue_inserted",
                "live_routing_granted",
                "unrestricted_paraphrase_qualified",
                "human_memorability_qualified",
            )
        ),
        "Selector formal gate not met",
    )
    verify_source_resources()
    target = {
        "revision": m["head"],
        "profile": m["native_profile"],
        "adapter_sha256": ADAPTER_SHA,
        "scope_limit": SCOPE_LIMIT,
        "scope": SCOPE,
    }
    row = {
        "model": m["native_profile"]["model_id"],
        "artifact": {
            "kind": "declared_runtime",
            "sha256": content_hash(target),
            "revision": m["head"],
        },
        "role": ROLE,
        "specialization": SPECIALIZATION,
        "difficulty": "standard",
        "scope": "Controlled typed lexical/voice/order plan selection; only independently reviewed safe frame renderings",
        "qualification_status": "offline_qualified",
        "case_count": 110,
        "passed": passed,
        "wilson_lower_95": grade["wilson_lower_95"],
        "target": 0.95,
        "suite_sha256": m["source_sha256"],
        "evidence_sha256": content_hash(e),
        "runtime": {"target": target, "model_scope": SCOPE},
        "limitations": [
            "Creator-reviewed exact model and deterministic adapter, independently reviewed safe typed frames only",
            "Three attempts per source; not 330 independent cases; all 330 meaning-safe required",
            "Not unrestricted generation, semantic judging, human memorability, codec recovery or a live role grant",
            "Observer verifies artifacts, not continuous independent live PID observation; official package establishes creator authenticity",
        ],
        "source_sha256": BASE_SOURCE_PINS,
        "recorded": _time(e["reviewed_at"]).date().isoformat(),
    }
    validate_catalogue({"schema": CATALOGUE_SCHEMA, "entries": [row]})
    return row


def load_bundled_selector_quality(
    catalogue: Sequence[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Only resource-backed exact record and catalogue pair can qualify this scope."""
    rows = load_catalogue() if catalogue is None else catalogue
    matching = [r for r in rows if r["role"] == ROLE or r["specialization"] == SPECIALIZATION]
    resource = files("potbot.evaluation").joinpath(EVIDENCE_FILE)
    if not resource.is_file():
        require(not matching, "Unmapped selector row without creator evidence")
        return None
    with resource.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    require(len(raw) <= 1024 * 1024, "Selector evidence exceeds bound")
    record = json.loads(raw, object_pairs_hook=_unique)
    row = creator_catalogue_entry(record)
    require(
        len(matching) == 1 and canonical_json(row) == canonical_json(matching[0]),
        "Packaged selector evidence and catalogue disagree",
    )
    return record, row


def exact_selector_quality(
    observed_target: object, *, scope: str, difficulty: str
) -> dict[str, Any] | None:
    """Quality only. An actual host owner/admission and safe-frame boundary are separate."""
    if scope != SCOPE or difficulty != "standard":
        return None
    loaded = load_bundled_selector_quality()
    if loaded is None:
        return None
    record, row = loaded
    if observed_target != row["runtime"]["target"]:
        return None
    return {
        "quality_eligible": True,
        "basis": "bundled_creator_reviewed_offline_qualification",
        "scope": SCOPE,
        "scope_limit": SCOPE_LIMIT,
        "difficulty": "standard",
        "evidence_sha256": row["evidence_sha256"],
        "manifest_sha256": content_hash(
            record.get("continuation_manifest", record.get("manifest"))
        ),
        "case_count": 110,
        "passed": row["passed"],
        "operator_qualification_required": False,
        "availability_checked": False,
        "live_admission_granted": False,
        "external_action_authority_granted": False,
    }


def release_resource_names(*, qualified: bool) -> tuple[str, ...]:
    """Exact inert evidence always shipped; actual creator record only if present."""
    extra = (EVIDENCE_FILE, "offline_model_qualifications.json") if qualified else ()
    return (*SOURCE_PINS, *extra)


def release_smoke_code(*, qualified: bool) -> str:
    return (
        "from potbot.evaluation.selector_creator_catalogue import "
        "load_bundled_selector_quality, verify_source_resources; "
        "verify_source_resources(); "
        f"assert bool(load_bundled_selector_quality()) == {qualified!r}; "
        "print('Installed selector evidence resource boundary verified')"
    )
