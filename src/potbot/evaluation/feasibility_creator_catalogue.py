"""Official-package quality record for the exact constrained rewrite composite.

The deterministic adapter, not the model, guarantees the style/edit predicate.
This resource verifies actual receipt-backed operational evidence and the
scoped benchmark observer signatures; it never executes archived Python,
admits a host/provider, grants action authority, or certifies general prose.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from importlib.resources import files
from typing import Any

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
from potbot.evaluation.selector_creator_catalogue import _fields, _sha, _signed, _time, require

ROLE = "bytefables_feasibility_preserving_rewrite_selection"
SCOPE = "bytefables-stateful-feasibility-preserving-controlled-rewrite-selection/1"
SCOPE_LIMIT = (
    "independently_reviewed_typed_frames_only_exact_stateful_feasibility_preserving_native_grammar_"
    "composite_not_standalone_model_quality_or_arbitrary_paraphrase"
)
SCHEMA = "potbot.bytefables-feasibility-preserving-creator-quality/1"
EVIDENCE_FILE = "bytefables_feasibility_creator_quality.json"
FINAL_DOMAIN = "Potbot stateful feasibility preserving grammar formal artifact final v1"
ACK_DOMAIN = "Potbot stateful feasibility preserving grammar formal artifact predispatch v1"
KEEP = "artifact_verification_only_no_independent_live_pid"
PREFIX = "potbot.bytefables-stateful-feasibility-preserving-selector-native-grammar-formal-"
MANIFEST_PINS = (
    "8a49b6539e960e203418b32cd00fe7896a04308a55e35ef5b8c6c2a5a320dbe5",
    "318747bd9fac44c35680d9cc692347c900a991edb5448c5fde6b0d0de52e5657",
    "84836595b90fe3b14305f9d11cd0ea794410135366983cb664c2ea87f2f0d2e6",
)
ACK_PINS = (
    "89d73c89ab9a4d1ec4009ff743b026cd70217dbe950b44cfd92b117715a08c63",
    "97b08447fbb12b4bac43f7430232edaa7b6d45dc34f861c26ebd36f8c263ce5f",
    "1c20fcac8217690cfd5949b06734f62874aefeb00e9652d0900b033e851752f7",
)
FINAL_SHA = "83c98f43ec7db4cee4b7832c032ff3d412a2aa438b750198386ae453e4fef70c"
GRADE_SHA = "fa7aa3419ec0989f08ecc20f4f4aa0cf75514b1db6b2ad814a7266c6030b2e03"
AUDIT_SHA = "5349b480c42a2a3a198b2bec35c85423e44d8cd04ff35bbf2ee4cf21ba284282"
PROFILE_SHA = "bfcceb8f278b101003c242d3e86d520280bc9ca3f1e5da337072cbed05f9e92a"
NATIVE_PROFILE_SHA = "86e28691a431640f3a3fe68c38a216730a65f68992f5037119e9a53a0f35ed6f"
GATE_SHA = "d040682e807532cfc5a216a628fca84f65d85751276dd5c9e51f556acfb1326d"
A0_LINEAGE_SHA = "5c971ad399b35ef98bda7e644a222049f7e1c1f400b18abb792f4c2da00d2bce"
SUFFIX_LINEAGE_SHA = "54834551d1a88cae6ae2a66f087db0c0b580904e2a1cb497c96cf07dde79be8b"
RECORD_VECTOR_SHA = "017a1766dd4abf070294be8e1ecc6f48a1b52ed70ab885e2f09346db7b756503"
PUBLIC_KEY = "94e04e820547be6dd57f94942604f0a0ee03129f9dc0fb1fb7cb1d8fabcfad98"
SOURCE_PINS = {
    "selector_evidence/controlled_rewrite_v1.py.txt": "2a83816294002b19e5dc01a04c349c6d27308c6fc4baf79cc39924d99b54abf7",
    "selector_evidence/selector_formal_v1.py.txt": "f34553a9c9c8e4a46f31947333802c790c5872a32dbbab3a0f0fd4b5bcc8df42",
    "feasibility_evidence/feasibility_selector.py.txt": "303676610797afb816998e0e89018520cc3cc3e9d45d15e2592d4c76e459d4ad",
    "feasibility_evidence/stateful_feasibility_formal_a1.py.txt": "f7577dc4bd9e156a970031f7d1f8f286a5c1548f12a3219447f73f2538b9304f",
    "feasibility_evidence/stateful_feasibility_formal_a2.py.txt": "06fb426f2231e9e867846398ca1f6d2e69d82213cfbd3e99a274fa4d12a6ed10",
}
RECORD_SHA = "334ef55646d48ddeb2b95bcb61e9e048cb42517fc5bbbab5e399091287eec78f"


def verify_feasibility_sources() -> None:
    root = files("potbot.evaluation")
    for name, digest in SOURCE_PINS.items():
        require(
            hashlib.sha256(root.joinpath(name).read_bytes()).hexdigest() == digest,
            "Installed feasibility evidence source differs",
        )


def feasibility_catalogue_entry(record: object) -> dict[str, Any]:
    """Reconstruct one scoped row from immutable actual evidence only."""
    e = _fields(
        record,
        "schema scope difficulty manifests acks final aggregate source_audit "
        "effective_profile native_profile source_pins reviewed_at",
    )
    require(
        content_hash(e) == RECORD_SHA
        and e["schema"] == SCHEMA
        and e["scope"] == SCOPE
        and e["difficulty"] == "standard"
        and e["source_pins"] == SOURCE_PINS,
        "Exact creator feasibility record differs",
    )
    manifests, acks = e["manifests"], e["acks"]
    require(
        type(manifests) is list and type(acks) is list and len(manifests) == len(acks) == 3,
        "Original A0/A1 plus A2 commitments required",
    )
    require(
        tuple(content_hash(x) for x in manifests) == MANIFEST_PINS
        and tuple(content_hash(x) for x in acks) == ACK_PINS,
        "Prior or final manifest/ACK differs",
    )
    m0, m1, m2 = manifests
    for m in manifests:
        require(
            m["schema"] == PREFIX + "manifest/1"
            and m["scope"] == SCOPE
            and m["scope_limit"] == SCOPE_LIMIT
            and m["observer_public_key"] == PUBLIC_KEY
            and m["effective_dev_profile_sha256"] == PROFILE_SHA
            and content_hash(m["gate"]) == GATE_SHA
            and m["source_audit_sha256"] == AUDIT_SHA,
            "Exact composite identity, gate, or source audit differs",
        )
    shared = (
        "head",
        "source_sha256",
        "static_template_sha256",
        "source_audit_sha256",
        "excluded_source_set_sha256",
        "author_commitment_sha256",
        "adapter_sha256",
        "helper_sha256",
        "native_template_sha256",
        "effective_dev_profile_sha256",
        "startup_identity_profile_sha256",
        "token_budget_sha256",
        "rows_sha256",
        "initial_requests_sha256",
        "dev_grade_sha256",
        "gate",
        "policy",
    )
    require(all(m0[k] == m1[k] == m2[k] for k in shared), "Original scope or schedule changed")
    require(
        content_hash(m1["zero_dispatch_lineage"]) == A0_LINEAGE_SHA
        and m1["zero_dispatch_lineage"] == m2["zero_dispatch_lineage"]
        and content_hash(m2["untouched_suffix_lineage"]) == SUFFIX_LINEAGE_SHA,
        "Immutable no-dispatch/untouched suffix lineage differs",
    )
    line = m2["untouched_suffix_lineage"]
    require(
        line["completed_prefix"] == line["first_untouched_index"] == 180
        and line["prior_held_actual_intents"]
        == line["prior_held_actual_raw_returns"]
        == line["prior_held_actual_terminals"]
        == 0
        and line["prior_held_cleanup_verified"] is True
        and line["no_guard_override"] is True
        and line["no_prior_intent_at_or_after_first_untouched"] is True
        and line["prior_plan_sha256"] == m1["plan_sha256"]
        and line["prior_manifest_sha256"] == MANIFEST_PINS[1]
        and line["prior_ack_sha256"] == ACK_PINS[1],
        "Prior preserved180 or untouched suffix invalid",
    )
    stamps = []
    for i, (m, envelope) in enumerate(zip(manifests, acks, strict=True)):
        statement = _signed(PUBLIC_KEY, envelope, ACK_DOMAIN)
        expected = {
            k: m[k]
            for k in (
                "scope",
                "plan_sha256",
                "rows_sha256",
                "initial_requests_sha256",
                "controller_sha256",
                "verifier_sha256",
                "supervisor_sha256",
                "source_audit_sha256",
                "token_budget_sha256",
            )
        }
        expected.update(
            schema=PREFIX + "artifact-predispatch/1",
            manifest_sha256=MANIFEST_PINS[i],
            fresh_guard_proof_sha256=_sha(statement["fresh_guard_proof_sha256"]),
            observed_at=statement["observed_at"],
            verification_scope=KEEP,
        )
        if i >= 1:
            expected["zero_dispatch_lineage_sha256"] = A0_LINEAGE_SHA
        if i == 2:
            expected["untouched_suffix_lineage_sha256"] = SUFFIX_LINEAGE_SHA
        stamp = _time(statement["observed_at"])
        require(
            statement == expected
            and _time(m["frozen_at"]) <= stamp
            and (not stamps or stamps[-1] <= _time(m["frozen_at"])),
            "Predispatch binding or chronology differs",
        )
        stamps.append(stamp)
    final = _signed(PUBLIC_KEY, e["final"], FINAL_DOMAIN)
    require(
        content_hash(e["final"]) == FINAL_SHA
        and final
        == {
            "schema": PREFIX + "artifact-final/1",
            "scope": SCOPE,
            "manifest_sha256": MANIFEST_PINS[2],
            "plan_sha256": m2["plan_sha256"],
            "ack_sha256": ACK_PINS[2],
            "segment_records": final["segment_records"],
            "verification_scope": KEEP,
            "completed_at": final["completed_at"],
        }
        and stamps[-1] <= _time(final["completed_at"]) <= _time(e["reviewed_at"]),
        "A2 final observer signature or chronology differs",
    )
    records = final["segment_records"]
    require(
        type(records) is list and len(records) == 11 and content_hash(records) == RECORD_VECTOR_SHA,
        "Exact combined all330 segment records required",
    )
    for i, raw in enumerate(records):
        s = _fields(
            raw,
            "start_index end_index_exclusive journal_sha256 native_log_sha256 owner_identity_sha256",
        )
        require(
            type(s["start_index"]) is type(s["end_index_exclusive"]) is int
            and s["start_index"] == i * 30
            and s["end_index_exclusive"] == (i + 1) * 30,
            "Missing or repeated segment",
        )
        for key in ("journal_sha256", "native_log_sha256", "owner_identity_sha256"):
            _sha(s[key])
        if i < 6:
            require(
                s
                == {
                    k: v
                    for k, v in line["prior_completed_segment_records"][i].items()
                    if k != "archive_sha256"
                },
                "Preserved original segment changed",
            )
    for key in ("journal_sha256", "native_log_sha256", "owner_identity_sha256"):
        require(len({x[key] for x in records}) == 11, "Repeated segment identity")
    audit, grade = e["source_audit"], e["aggregate"]
    require(
        content_hash(audit) == AUDIT_SHA
        and audit["schema"] == PREFIX + "source-audit/1"
        and audit["scope"] == SCOPE
        and audit["scope_limit"] == SCOPE_LIMIT
        and audit["inputs_sha256"] == m2["source_sha256"]
        and audit["static_template_sha256"] == m2["static_template_sha256"]
        and audit["source_family_count"] == audit["feasible_group_count"] == 110
        and audit["rendering_count"] == audit["safe_rendering_count"] == 1008
        and _time(audit["reviewed_at"]) <= _time(m0["frozen_at"])
        and content_hash(e["effective_profile"]) == PROFILE_SHA
        and content_hash(e["native_profile"]) == NATIVE_PROFILE_SHA,
        "Exact independently reviewed source/native profile differs",
    )
    hist = grade["actual_choice_histogram"]
    require(
        content_hash(grade) == GRADE_SHA
        and grade["schema"] == PREFIX + "quality-candidate/1"
        and grade["scope"] == SCOPE
        and grade["scope_limit"] == SCOPE_LIMIT
        and grade["manifest_sha256"] == MANIFEST_PINS[2]
        and grade["ack_sha256"] == ACK_PINS[2]
        and grade["plan_sha256"] == m2["plan_sha256"]
        and grade["observer_final_sha256"] == FINAL_SHA
        and grade["untouched_suffix_lineage_sha256"] == SUFFIX_LINEAGE_SHA
        and grade["groups"] == grade["groups_passed"] == 110
        and grade["attempts"] == grade["safe_attempts"] == grade["unique_noncopies"] == 330
        and grade["prior_preserved_actual_attempts"] == 180
        and grade["new_untouched_suffix_actual_attempts"] == 150
        and grade["strict_threshold_met"] is True
        and grade["operational_gate_met"] is True
        and math.isclose(grade["wilson_lower_95"], _wilson(110, 110), abs_tol=1e-9, rel_tol=0)
        and grade["minimum_group_edit"] >= 0.20
        and grade["style_achieved_attempts"] >= 220
        and grade["quality_guaranteed_by_deterministic_constraints"] is True
        and grade["actual_native_multi_choice_attempts"] == 329
        and grade["actual_native_singleton_attempts"] == hist["1"] == 1
        and sum(hist.values()) == 330
        and all(
            grade[k] is False
            for k in (
                "standalone_model_style_or_edit_qualified",
                "unrestricted_paraphrase_qualified",
                "human_memorability_qualified",
                "publisher_release_attested",
                "catalogue_inserted",
                "live_routing_granted",
            )
        ),
        "Actual constrained composite formal gate not satisfied",
    )
    verify_feasibility_sources()
    target = {
        "revision": m2["head"],
        "native_profile": e["native_profile"],
        "effective_profile": e["effective_profile"],
        "scope": SCOPE,
        "scope_limit": SCOPE_LIMIT,
        "presentation": "feasibility-preserving",
    }
    row = {
        "model": e["native_profile"]["model_id"],
        "artifact": {
            "kind": "declared_runtime",
            "sha256": content_hash(target),
            "revision": m2["head"],
        },
        "role": ROLE,
        "specialization": SCOPE,
        "difficulty": "standard",
        "scope": "Exact feasibility-preserving typed renderer + stateful native whole-plan grammar composite; operational model completion only",
        "qualification_status": "offline_qualified",
        "case_count": 110,
        "passed": 110,
        "wilson_lower_95": grade["wilson_lower_95"],
        "target": 0.95,
        "suite_sha256": m2["source_sha256"],
        "evidence_sha256": RECORD_SHA,
        "runtime": {"target": target, "model_scope": SCOPE},
        "limitations": [
            "Creator-reviewed exact Qwen3.5 9B model/runtime and deterministic constrained adapter; independently reviewed typed frames only",
            "110 independent source groups and all 330 strict native attempts; 329 actual multi-choice, one singleton",
            "Style/edit gate is satisfied by deterministic feasibility construction, not standalone LLM quality",
            "No arbitrary paraphrase, free-text generation, semantic judging, memorability or codec recovery",
            "Observer verifies immutable artifacts, not continuous independent live PID; current host ownership, availability and admission remain separate",
        ],
        "source_sha256": SOURCE_PINS,
        "recorded": _time(e["reviewed_at"]).date().isoformat(),
    }
    validate_catalogue({"schema": CATALOGUE_SCHEMA, "entries": [row]})
    return row


def load_bundled_feasibility_quality(
    catalogue: Sequence[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    rows = load_catalogue() if catalogue is None else catalogue
    matching = [r for r in rows if r["role"] == ROLE or r["specialization"] == SCOPE]
    resource = files("potbot.evaluation").joinpath(EVIDENCE_FILE)
    if not resource.is_file():
        require(not matching, "Feasibility row without creator evidence")
        return None
    with resource.open("rb") as stream:
        raw = stream.read(128 * 1024 + 1)
    require(len(raw) <= 128 * 1024, "Feasibility creator record exceeds bound")
    record = json.loads(raw, object_pairs_hook=_unique)
    row = feasibility_catalogue_entry(record)
    require(
        len(matching) == 1 and canonical_json(row) == canonical_json(matching[0]),
        "Packaged feasibility creator evidence and catalogue differ",
    )
    return record, row


def exact_feasibility_quality(
    observed_target: object, *, scope: str, difficulty: str
) -> dict[str, Any] | None:
    if scope != SCOPE or difficulty != "standard":
        return None
    loaded = load_bundled_feasibility_quality()
    if loaded is None or observed_target != loaded[1]["runtime"]["target"]:
        return None
    return {
        "quality_eligible": True,
        "basis": "bundled_creator_reviewed_offline_composite",
        "scope": SCOPE,
        "scope_limit": SCOPE_LIMIT,
        "difficulty": "standard",
        "evidence_sha256": RECORD_SHA,
        "case_count": 110,
        "passed": 110,
        "quality_guaranteed_by_deterministic_constraints": True,
        "standalone_model_style_or_edit_qualified": False,
        "operator_qualification_required": False,
        "availability_checked": False,
        "live_admission_granted": False,
        "external_action_authority_granted": False,
    }


def release_resource_names(*, qualified: bool) -> tuple[str, ...]:
    return (
        *SOURCE_PINS,
        *((EVIDENCE_FILE, "offline_model_qualifications.json") if qualified else ()),
    )


def release_smoke_code(*, qualified: bool) -> str:
    return (
        "from potbot.evaluation.feasibility_creator_catalogue import "
        "load_bundled_feasibility_quality, verify_feasibility_sources; "
        "verify_feasibility_sources(); "
        f"assert bool(load_bundled_feasibility_quality()) == {qualified!r}; "
        "print('Installed scoped feasibility creator evidence verified')"
    )
