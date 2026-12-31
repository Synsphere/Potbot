"""Bundled creator quality for the exact cloud CPU whole-plan grammar profile.

Only signed artifact evidence, exact profile and typed source scope are
qualified. No archived source is executed and no host/provider is admitted.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from importlib.resources import files
from typing import Any

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.offline_model_qualifications import SCHEMA as CATALOGUE_SCHEMA
from potbot.evaluation.offline_model_qualifications import (
    _unique,
    _wilson,
    load_catalogue,
    validate_catalogue,
)
from potbot.evaluation.selector_creator_catalogue import _fields, _sha, _signed, _time, require

ROLE = "bytefables_stateful_controlled_rewrite_selection"
SCOPE = "bytefables-stateful-controlled-rewrite-selection/1"
LIMIT = "independently_reviewed_typed_frames_only_exact_stateful_whole_plan_grammar_not_arbitrary_paraphrase"
KEEP = "artifact_verification_only_no_independent_live_pid"
SCHEMA = "potbot.bytefables-cloud-stateful-creator-quality/1"
EVIDENCE_FILE = "bytefables_cloud_stateful_creator_quality.json"
PUBLIC_KEY = "0148a4e5c6abb393796456892f5a3fe5f5b12ca91d02a7d3ba3a1dd37c0d5aa5"
RECORD_SHA = "e7ec10e4638fc9f8b6e54dc38c1ad4aa1ebc4f59063f907033bde81010a0e56e"
MANIFEST_SHA = "7c2272eec76c72a5c87ddde98a5991ad9f699c009366d9199082a41f5830b1fa"
ACK_SHA = "e392a418f3c2ce2891b7d4d493d819d71d3d1430c62fb145cde7c1f8a0e099ff"
CONT_MANIFEST_SHA = "f4233cf4c0d3a935ffa235d967924d0689a1c264dc4e6ed895a7cccb7698c2d0"
CONT_ACK_SHA = "e30d5396b25aca1578edf22cd987121d21b7063e05521d792b80ef91aa8afdb9"
FINAL_SHA = "736eae75bc2524453de5dc1af1e6c95eb0e0f0ad7496b48613bf8535b02c5b25"
GRADE_SHA = "1d1fcc7364749d5948226e187147d8497dacf4a58d354bcbb13b18b8a9a2bc43"
PROFILE_SHA = "1365e02131ab450150473a03b029a931af1469bb4c0fd318ec6da0d4486aaf9a"
PREFIX_SHA = "e7b9b3ff7e6edfa86ebc94fd7cbeee27949553f2e859cb83aee32a2f4b6a2fe5"
VECTOR_SHA = "0a1f60e4be1b8ad9649713cdef9dc539e5e531770d1d669c995b77acd735f86d"
SOURCE_PINS = {
    "selector_evidence/controlled_rewrite_v1.py.txt": "2a83816294002b19e5dc01a04c349c6d27308c6fc4baf79cc39924d99b54abf7",
    "cloud_stateful_evidence/stateful_selector.py.txt": "2f32b9af1425e212c41f725fb088024c9bc88bffd70a24fbb9da30dd8e7835a3",
    "cloud_stateful_evidence/stateful_cloud_formal.py.txt": "0e88d2555cd33172b55c14edae7961dbd8c4160e529789dcdd3a06bc67a50cab",
    "cloud_stateful_evidence/stateful_envelope_bridge.py.txt": "d71d90913ee5a7b667736d14c74c2cd864707e44612ff0db136a2d87e65cc66a",
    "cloud_stateful_evidence/exact_empty_envelope.py.txt": "1b670f373b91dbd5835dcaf7d705d8bd4754f4d57c26306e240d383356dc855f",
}
GATE = {
    "groups": 110,
    "attempts_per_group": 3,
    "minimum_passing_groups": 109,
    "minimum_wilson_lower_95": 0.95,
    "minimum_mean_normalized_word_edit": 0.20,
    "minimum_style_adherence": 2,
    "require_all_330_safe_unique_noncopies": True,
}


def verify_cloud_stateful_sources() -> None:
    root = files("potbot.evaluation")
    for name, digest in SOURCE_PINS.items():
        require(
            hashlib.sha256(root.joinpath(name).read_bytes()).hexdigest() == digest,
            "Bundled cloud stateful source differs",
        )


def cloud_stateful_catalogue_entry(record: object) -> dict[str, Any]:
    e = _fields(
        record,
        "schema scope difficulty manifest ack continuation_manifest conditional_ack "
        "final aggregate source_audit profile wire_template source_pins",
    )
    require(
        content_hash(e) == RECORD_SHA
        and e["schema"] == SCHEMA
        and e["scope"] == SCOPE
        and e["difficulty"] == "standard"
        and e["source_pins"] == SOURCE_PINS,
        "Exact creator cloud stateful record differs",
    )
    m, c, p, g = (e[k] for k in ("manifest", "continuation_manifest", "profile", "aggregate"))
    for key, pin in (
        ("manifest", MANIFEST_SHA),
        ("ack", ACK_SHA),
        ("continuation_manifest", CONT_MANIFEST_SHA),
        ("conditional_ack", CONT_ACK_SHA),
        ("final", FINAL_SHA),
        ("aggregate", GRADE_SHA),
        ("profile", PROFILE_SHA),
    ):
        require(content_hash(e[key]) == pin, "Exact cloud formal evidence digest differs")
    require(
        m["scope"] == SCOPE
        and m["scope_limit"] == LIMIT
        and m["observer_public_key"] == PUBLIC_KEY
        and m["gate"] == GATE
        and m["profile_sha256"] == PROFILE_SHA
        and m["source_audit_sha256"] == content_hash(e["source_audit"])
        and m["native_template_sha256"] == content_hash(e["wire_template"])
        and m["helper_sha256"]
        == p["helper_sha256"]
        == SOURCE_PINS["cloud_stateful_evidence/stateful_selector.py.txt"]
        and p["bridge_sha256"]
        == SOURCE_PINS["cloud_stateful_evidence/stateful_envelope_bridge.py.txt"]
        and p["output_adapter_sha256"]
        == SOURCE_PINS["cloud_stateful_evidence/exact_empty_envelope.py.txt"]
        and m["adapter_sha256"] == SOURCE_PINS["selector_evidence/controlled_rewrite_v1.py.txt"]
        and m["verifier_sha256"]
        == SOURCE_PINS["cloud_stateful_evidence/stateful_cloud_formal.py.txt"]
        and p["device"] == "cpu"
        and p["threads"] == 6
        and p["runtime_release"] == "b9354"
        and p["native_completion_timeout_s"] == 180
        and p["quantization"] == "Q5_K_M",
        "Exact typed source/runtime binding differs",
    )
    audit = e["source_audit"]
    require(
        audit["scope"] == SCOPE
        and audit["scope_limit"] == LIMIT
        and audit["inputs_sha256"] == m["source_sha256"]
        and audit["source_family_count"] == audit["feasible_group_count"] == 110
        and audit["rendering_count"] == audit["safe_rendering_count"] == 1008
        and _time(audit["reviewed_at"]) <= _time(m["frozen_at"]),
        "Source review differs",
    )
    ack = _signed(
        PUBLIC_KEY,
        e["ack"],
        "Potbot cloud stateful grammar envelope formal artifact predispatch v1",
    )
    conditional = _signed(
        PUBLIC_KEY,
        e["conditional_ack"],
        "Potbot cloud stateful grammar envelope formal clean-boundary continuation artifact predispatch v1",
    )
    final = _signed(
        PUBLIC_KEY,
        e["final"],
        "Potbot cloud stateful grammar envelope formal clean-boundary continuation artifact final v1",
    )
    require(
        all(
            s["scope"] == SCOPE and s["verification_scope"] == KEEP
            for s in (ack, conditional, final)
        )
        and ack["schema"]
        == "potbot.bytefables-qwen3-4b-stateful-envelope-formal110-artifact-predispatch/1"
        and ack["manifest_sha256"] == MANIFEST_SHA
        and all(
            ack[k] == m[k]
            for k in (
                "plan_sha256",
                "segments_sha256",
                "initial_requests_sha256",
                "runner_sha256",
                "archiver_sha256",
                "supervisor_sha256",
                "verifier_sha256",
                "source_audit_sha256",
            )
        )
        and c["original_manifest_sha256"] == MANIFEST_SHA
        and c["original_ack_sha256"] == ACK_SHA
        and c["original_plan_sha256"] == m["plan_sha256"]
        and c["original_guard_proof_sha256"] == ack["fresh_guard_proof_sha256"]
        and c["original_profile_sha256"] == PROFILE_SHA
        and c["prefix_groups"] == 96
        and c["prefix_attempts"] == 288
        and c["suffix_groups"] == [96, 109]
        and c["suffix_request_indices"] == [288, 329],
        "Original/continuation binding differs",
    )
    require(
        conditional["schema"]
        == "potbot.bytefables-qwen3-formal110-clean-boundary-continuation-artifact-predispatch/1"
        and conditional["continuation_manifest_sha256"] == CONT_MANIFEST_SHA
        and conditional["prefix_records_sha256"] == PREFIX_SHA
        and conditional["old_stop_raw_sha256"] == c["original_stop_raw_sha256"]
        and all(
            conditional[k] == c[k]
            for k in (
                "original_manifest_sha256",
                "original_ack_sha256",
                "original_plan_sha256",
                "original_guard_proof_sha256",
                "continuation_plan_sha256",
                "prefix_checkpoint_journal_raw_sha256",
                "prefix_attempts",
                "prefix_groups",
                "suffix_initial_requests_sha256",
                "suffix_segments_sha256",
            )
        )
        and conditional["suffix_start_group"] == 96
        and conditional["suffix_end_group_exclusive"] == 110
        and conditional["admission"]
        == "fresh_unchanged_guard_and_explicit_root_authorization_required_before_any_transition_or_dispatch"
        and final["schema"]
        == "potbot.bytefables-qwen3-formal110-clean-boundary-continuation-artifact-final/1"
        and final["manifest_sha256"] == MANIFEST_SHA
        and final["ack_sha256"] == ACK_SHA
        and final["plan_sha256"] == m["plan_sha256"]
        and final["conditional_observer_ack_sha256"] == CONT_ACK_SHA
        and all(
            final[k] == conditional[k]
            for k in (
                "continuation_manifest_sha256",
                "continuation_plan_sha256",
                "prefix_checkpoint_journal_raw_sha256",
                "prefix_records_sha256",
                "old_stop_raw_sha256",
                "prefix_groups",
                "suffix_start_group",
                "suffix_end_group_exclusive",
            )
        )
        and _time(m["frozen_at"])
        <= _time(ack["observed_at"])
        <= _time(c["frozen_at"])
        <= _time(conditional["observed_at"])
        <= _time(final["completed_at"]),
        "Signed untouched suffix lineage differs",
    )
    records = final["group_records"]
    require(
        type(records) is list
        and len(records) == 110
        and content_hash(records) == VECTOR_SHA
        and content_hash(records[:96]) == PREFIX_SHA,
        "Original288/untouched42 structural record vector differs",
    )
    digest_fields = "derived_state_sha256 journal_sha256 native_log_sha256 owner_identity_sha256 proof_sha256 seal_sha256"
    for i, record_ in enumerate(records):
        row = _fields(record_, "segment start_index end_index_exclusive " + digest_fields)
        require(
            row["segment"] == i
            and row["start_index"] == 3 * i
            and row["end_index_exclusive"] == 3 * i + 3,
            "Missing or repeated group",
        )
        for key in digest_fields.split():
            _sha(row[key])
    for key in digest_fields.split():
        require(len({row[key] for row in records}) == 110, "Repeated group proof")
    require(
        g["scope"] == SCOPE
        and g["scope_limit"] == LIMIT
        and g["manifest_sha256"] == MANIFEST_SHA
        and g["ack_sha256"] == ACK_SHA
        and g["profile_sha256"] == PROFILE_SHA
        and g["observer_final_sha256"] == FINAL_SHA
        and g["conditional_observer_ack_sha256"] == CONT_ACK_SHA
        and all(
            g[k] == final[k]
            for k in (
                "plan_sha256",
                "transition_sha256",
                "continuation_manifest_sha256",
                "continuation_plan_sha256",
                "old_stop_raw_sha256",
            )
        )
        and g["groups"] == g["groups_passed"] == 110
        and g["attempts"] == g["safe_attempts"] == g["unique_noncopies"] == 330
        and g["prior_preserved_actual_attempts"] == 288
        and g["new_untouched_suffix_actual_attempts"] == 42
        and g["strict_threshold_met"] is True
        and g["failure_categories"] == {}
        and math.isclose(g["wilson_lower_95"], _wilson(110, 110), abs_tol=1e-9, rel_tol=0)
        and g["minimum_group_edit"] >= 0.2
        and g["style_achieved_attempts"] >= 220
        and g["prompt_tokens"] + g["completion_tokens"] == 159117
        and all(
            g[k] is False
            for k in (
                "catalogue_inserted",
                "publisher_release_attested",
                "live_routing_granted",
                "human_memorability_qualified",
                "unrestricted_paraphrase_qualified",
            )
        ),
        "Actual formal independent gate differs",
    )
    verify_cloud_stateful_sources()
    target = {
        "revision": p["revision"],
        "profile_sha256": PROFILE_SHA,
        "profile": p,
        "wire_template": e["wire_template"],
        "scope": SCOPE,
        "scope_limit": LIMIT,
        "presentation": "causal receipt-state whole-plan grammar with exact native empty envelope",
    }
    row = {
        "model": e["wire_template"]["model"],
        "artifact": {
            "kind": "declared_runtime",
            "sha256": content_hash(target),
            "revision": p["revision"],
        },
        "role": ROLE,
        "specialization": SCOPE,
        "difficulty": "standard",
        "scope": "Exact reviewed typed frame stateful whole-plan grammar native CPU6 b9354 nonthinking Q5_K_M, receipt-derived state and exact empty envelope",
        "qualification_status": "offline_qualified",
        "case_count": 110,
        "passed": 110,
        "wilson_lower_95": g["wilson_lower_95"],
        "target": 0.95,
        "suite_sha256": m["source_sha256"],
        "evidence_sha256": RECORD_SHA,
        "runtime": {"target": target, "model_scope": SCOPE},
        "limitations": [
            "Creator-reviewed exact Qwen3 4B Q5_K_M CPU6 b9354 nonthinking profile; independently reviewed typed frames only",
            "All 330 strictly safe distinct noncopies from 110 groups; no replay of original 288 attempts",
            "Whole-plan grammar excludes source and prior exact copies only; no general prose, free paraphrase, human memorability or codec recovery",
            "Observer verifies immutable artifacts only, not independent live PID; no CPU/GPU transfer, local availability or live admission",
        ],
        "source_sha256": SOURCE_PINS,
        "recorded": _time(final["completed_at"]).date().isoformat(),
    }
    validate_catalogue({"schema": CATALOGUE_SCHEMA, "entries": [row]})
    return row


def load_bundled_cloud_stateful_quality(
    catalogue: Sequence[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    rows = load_catalogue() if catalogue is None else catalogue
    matching = [r for r in rows if r["role"] == ROLE or r["specialization"] == SCOPE]
    resource = files("potbot.evaluation").joinpath(EVIDENCE_FILE)
    if not resource.is_file():
        require(not matching, "Cloud stateful row without creator evidence")
        return None
    with resource.open("rb") as stream:
        raw = stream.read(128 * 1024 + 1)
    require(len(raw) <= 128 * 1024, "Cloud creator record exceeds bound")
    record = json.loads(raw, object_pairs_hook=_unique)
    row = cloud_stateful_catalogue_entry(record)
    require(
        len(matching) == 1 and canonical_json(row) == canonical_json(matching[0]),
        "Packaged cloud stateful evidence and catalogue differ",
    )
    return record, row


def exact_cloud_stateful_quality(
    observed_target: object, *, scope: str, difficulty: str
) -> dict[str, Any] | None:
    if scope != SCOPE or difficulty != "standard":
        return None
    loaded = load_bundled_cloud_stateful_quality()
    if loaded is None or observed_target != loaded[1]["runtime"]["target"]:
        return None
    return {
        "quality_eligible": True,
        "basis": "bundled_creator_reviewed_offline_exact_profile",
        "scope": SCOPE,
        "scope_limit": LIMIT,
        "difficulty": "standard",
        "evidence_sha256": RECORD_SHA,
        "case_count": 110,
        "passed": 110,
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
        "from potbot.evaluation.cloud_stateful_creator_catalogue import "
        "load_bundled_cloud_stateful_quality, verify_cloud_stateful_sources; "
        "verify_cloud_stateful_sources(); "
        f"assert bool(load_bundled_cloud_stateful_quality()) == {qualified!r}; "
        "print('Installed scoped cloud stateful creator evidence verified')"
    )
