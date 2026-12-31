"""Exact A1 creator continuation candidate, never a clean-run or live grant.

Only the original independently observed stopped 164-attempt prefix and the
signed continuation of its never-dispatched suffix can be represented here.
The archived raw stop/guard/receipt proofs are committed by exact hashes, not
replaced by a synthesized clean history. There is no generic retry permission.
"""

from __future__ import annotations

import math
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation import selector_creator_catalogue as base

SCHEMA = "potbot.bytefables-controlled-selector-continuation-creator-release/1"
MANIFEST = "potbot.bytefables-controlled-selector-continuation-manifest/1"
ACK = "potbot.bytefables-controlled-selector-continuation-artifact-predispatch/1"
FINAL = "potbot.bytefables-controlled-selector-continuation-artifact-final/1"
GRADE = "potbot.bytefables-controlled-selector-continuation-quality-candidate/1"
# Frozen actual public lineage commitments, not a positive grade.
A1_PINS = {
    "original_manifest_sha256": "5100b2d5573e5e73fa6794be05519c29250eeccda59163f62495ba048c35836a",
    "original_plan_sha256": "ea91a31920b6a79b6988b07ff15401c99988d2a4febb8117c201a311e626cf43",
    "original_ack_sha256": "f410444985f767061517f4a7ae0257b8ef38fa7dd1197bed0b99432ae7b2d315",
    "original_controller_sha256": "61165dca14fb694864ef41e0af677b23fd3b834bbd90f3460b8983319fcd0b45",
    "original_verifier_sha256": "f34553a9c9c8e4a46f31947333802c790c5872a32dbbab3a0f0fd4b5bcc8df42",
    "continuation_manifest_sha256": "62c3fc0f0b16c12f6cac56de8ca829bd76e708c79d32c66b262f61afbe41ba41",
    "continuation_ack_sha256": "2cc40b5bd00d5dffbd5db94794be33760bd29a3dcfee3e635353e586ec45685d",
    "continuation_controller_sha256": "116c481267011d61de6050d5504ff60317e5b4b46ca7ad891a79e60e6ca4e872",
    "continuation_verifier_sha256": "3adec8ba34e5636fa661ad198a4677c9bd9971753fdca3fdec326487ff5878e8",
    "proposal_sha256": "6b7682b219ec50feb1e97b8d5eee7aedfcea3c4c35f249ece275b3b773872696",
    "fresh_guard_proof_sha256": "26713de0718213cb21249d1e10e3966993d884b16ab65912ba93d414d2d2f90d",
    "prefix_records_sha256": "8c297c36056cae9ed58dd5c42eecb4a7eaa4e599a6f40a98f5a723f024b8a5ae",
    "stopped_event_sha256": "e8891f4af566d9088037141891bcb5a5cef6c203cb2f2f58cfe4a18370d4ac55",
    "terminal_cleanup_sha256": "93ba31c2fc70847ad8bbb80770deb591677223ae7a870136f317473dd16fd20c",
    "native_rows_sha256": "9e4a67a0377489b5b012c74dfe63928a47532e6de1cec21b9aefbe3d9e9e2864",
    "suffix_rows_sha256": "fe10437df85fce062f9bc6b55dea32b7b9d22053bc9c9a65c4c2353a15cca20f",
    "stopped_journal_sha256": "9d893590b4454f97f155e29515bcb8a03727fee8d480dccceaa2bdf21c00e9a8",
    "stopped_native_log_sha256": "7b0c2b746c961431b315a6c876c6236dfaf96f19f2ea33967dd914586444bc8f",
}

require = base.require
h = content_hash


def continuation_catalogue_entry(record: object) -> dict[str, Any]:
    """Reconstruct exact A1+suffix quality row after independent 330-attempt grade."""
    e = base._fields(
        record,
        "schema scope difficulty original_manifest original_ack source_audit "
        "continuation_manifest continuation_ack continuation_final original_stop original_cleanup "
        "aggregate aggregate_sha256 independent_grade_sha256 source_pins reviewed_at",
    )
    m = e["original_manifest"]
    cm = e["continuation_manifest"]
    audit = e["source_audit"]
    grade = base._fields(
        e["aggregate"],
        "schema scope scope_limit original_manifest_sha256 original_plan_sha256 "
        "continuation_manifest_sha256 continuation_ack_sha256 observer_statement_sha256 original_attempts "
        "continuation_attempts attempts groups groups_passed safe_attempts unsafe_or_invalid_attempts "
        "wilson_lower_95 strict_threshold_met groups_with_minimum_noncopy mean_group_edit "
        "publisher_release_attested catalogue_inserted live_routing_granted unrestricted_paraphrase_qualified "
        "human_memorability_qualified",
    )
    for value in (e, m, cm, audit, grade):
        require(type(value) is dict, "Invalid lineage object")
        for k, v in value.items():
            if k.endswith("_sha256"):
                base._sha(v)
    require(
        e["schema"] == SCHEMA
        and e["scope"] == m["scope"] == grade["scope"] == base.SCOPE
        and e["difficulty"] == "standard"
        and m["schema"] == base.MANIFEST
        and m["scope_limit"] == audit["scope_limit"] == grade["scope_limit"] == base.SCOPE_LIMIT
        and m["adapter_sha256"] == audit["adapter_sha256"] == base.ADAPTER_SHA
        and h(m["native_profile"]) == base.PROFILE_SHA
        and h(m["gate"]) == base.GATE_SHA
        and m["native_template_sha256"] == base.TEMPLATE_SHA
        and m["policy"] == base.POLICY
        and h(m) == A1_PINS["original_manifest_sha256"] == grade["original_manifest_sha256"]
        and h(e["original_ack"]) == A1_PINS["original_ack_sha256"]
        and h(cm)
        == A1_PINS["continuation_manifest_sha256"]
        == grade["continuation_manifest_sha256"]
        and h(e["continuation_ack"])
        == A1_PINS["continuation_ack_sha256"]
        == grade["continuation_ack_sha256"]
        and m["controller_sha256"] == A1_PINS["original_controller_sha256"]
        and m["native_rows_sha256"] == A1_PINS["native_rows_sha256"]
        and e["source_pins"] == base.SOURCE_PINS
        and A1_PINS["original_verifier_sha256"]
        == base.BASE_SOURCE_PINS["selector_evidence/selector_formal_v1.py.txt"]
        and A1_PINS["continuation_verifier_sha256"]
        == base.CONTINUATION_SOURCE_PINS["selector_evidence/selector_continuation_v1.py.txt"]
        and h(audit) == m["source_audit_sha256"]
        and audit["inputs_sha256"] == m["source_sha256"]
        and audit["static_prompt_sha256"] == m["static_prompt_sha256"]
        and audit["excluded_source_set_sha256"] == m["excluded_source_set_sha256"]
        and audit["source_family_count"] == audit["feasible_group_count"] == 110
        and audit["rendering_count"] == audit["safe_rendering_count"]
        and e["aggregate_sha256"] == h(grade)
        and base._time(audit["reviewed_at"]) <= base._time(m["frozen_at"]),
        "Exact original/continuation candidate lineage differs",
    )
    pin_names = (
        "original_manifest_sha256",
        "original_plan_sha256",
        "original_ack_sha256",
        "original_controller_sha256",
        "original_verifier_sha256",
        "continuation_controller_sha256",
        "continuation_verifier_sha256",
        "proposal_sha256",
        "fresh_guard_proof_sha256",
        "prefix_records_sha256",
        "stopped_event_sha256",
        "terminal_cleanup_sha256",
        "native_rows_sha256",
        "suffix_rows_sha256",
    )
    expected = {name: A1_PINS[name] for name in pin_names}
    expected.update(
        {
            "schema": MANIFEST,
            "scope": base.SCOPE,
            "start_index": 164,
            "end_index_exclusive": 330,
            "profile_sha256": base.PROFILE_SHA,
            "frozen_at": cm["frozen_at"],
        }
    )
    require(cm == expected, "Exact continuation manifest contract differs")
    stop = base._fields(e["original_stop"], "error error_kind phase time")
    cleanup = base._fields(
        e["original_cleanup"], "model_listeners owned_pid owned_pid_absent phase settled time"
    )
    require(
        h(stop) == A1_PINS["stopped_event_sha256"]
        and h(cleanup) == A1_PINS["terminal_cleanup_sha256"]
        and stop["phase"] == "stopped"
        and stop["error_kind"] == "InvalidInputError"
        and stop["error"] == "Publisher exact device or GPU resource guard failed"
        and cleanup["phase"] == "cleanup"
        and type(cleanup["settled"]) is int
        and cleanup["settled"] == 14
        and cleanup["owned_pid_absent"] is True
        and cleanup["model_listeners"] == []
        and base._time(cleanup["time"]) <= base._time(stop["time"]) < base._time(cm["frozen_at"]),
        "Actual original hard stop removed, changed or not settled",
    )
    pub = base._sha(m["observer_public_key"])
    original_ack = base._signed(
        pub, e["original_ack"], "Potbot controlled selector artifact predispatch v1"
    )
    require(
        original_ack
        == {
            "schema": base.ACK,
            "scope": base.SCOPE,
            "manifest_sha256": h(m),
            "plan_sha256": A1_PINS["original_plan_sha256"],
            "native_rows_sha256": m["native_rows_sha256"],
            "controller_sha256": m["controller_sha256"],
            "source_audit_sha256": m["source_audit_sha256"],
            "verification_scope": base.KEEP,
            "observed_at": original_ack.get("observed_at"),
        }
        and base._time(m["frozen_at"])
        <= base._time(original_ack["observed_at"])
        < base._time(stop["time"]),
        "Original signed benchmark ACK differs",
    )
    ack = base._signed(
        pub,
        e["continuation_ack"],
        "Potbot controlled selector continuation artifact predispatch v1",
    )
    ack_expected = {
        k: cm[k]
        for k in (
            "original_manifest_sha256",
            "original_plan_sha256",
            "original_ack_sha256",
            "prefix_records_sha256",
            "stopped_event_sha256",
            "fresh_guard_proof_sha256",
            "continuation_controller_sha256",
            "continuation_verifier_sha256",
            "suffix_rows_sha256",
        )
    }
    ack_expected.update(
        {
            "schema": ACK,
            "scope": base.SCOPE,
            "continuation_manifest_sha256": h(cm),
            "verification_scope": base.KEEP,
            "observed_at": ack.get("observed_at"),
        }
    )
    require(
        ack == ack_expected and base._time(cm["frozen_at"]) <= base._time(ack["observed_at"]),
        "Continuation fresh guard / observer ACK differs",
    )
    final = base._signed(
        pub, e["continuation_final"], "Potbot controlled selector continuation artifact final v1"
    )
    prefix = final.get("original_prefix_records")
    suffix = final.get("suffix_records")
    require(
        final
        == {
            "schema": FINAL,
            "scope": base.SCOPE,
            "continuation_manifest_sha256": h(cm),
            "continuation_ack_sha256": h(e["continuation_ack"]),
            "original_manifest_sha256": h(m),
            "original_plan_sha256": A1_PINS["original_plan_sha256"],
            "original_ack_sha256": h(e["original_ack"]),
            "original_prefix_records": prefix,
            "suffix_records": suffix,
            "verification_scope": base.KEEP,
            "completed_at": final.get("completed_at"),
        }
        and h(final) == grade["observer_statement_sha256"]
        and base._time(ack["observed_at"])
        <= base._time(final["completed_at"])
        <= base._time(e["reviewed_at"])
        and type(prefix) is list
        and len(prefix) == 6
        and h(prefix) == A1_PINS["prefix_records_sha256"]
        and type(suffix) is list
        and 6 <= len(suffix) <= 166,
        "Incomplete or altered continuation final lineage",
    )
    require(
        prefix[-1]["journal_sha256"] == A1_PINS["stopped_journal_sha256"]
        and prefix[-1]["native_log_sha256"] == A1_PINS["stopped_native_log_sha256"],
        "Original raw stop archive not preserved",
    )
    cursor = 0
    owners: set[str] = set()
    journals: set[str] = set()
    for i, raw in enumerate([*prefix, *suffix]):
        s = base._fields(
            raw,
            "start_index end_index_exclusive journal_sha256 native_log_sha256 owner_identity_sha256",
        )
        owner, journal = base._sha(s["owner_identity_sha256"]), base._sha(s["journal_sha256"])
        base._sha(s["native_log_sha256"])
        end = s["end_index_exclusive"]
        require(
            type(s["start_index"]) is int
            and s["start_index"] == cursor
            and type(end) is int
            and cursor < end <= min(330, cursor + 30)
            and owner not in owners
            and journal not in journals
            and (i >= 6 or end == ([30, 60, 90, 120, 150, 164][i]))
            and (i < 6 or cursor >= 164),
            "Missing, duplicate or out-of-order continuation attempts",
        )
        cursor = end
        owners.add(owner)
        journals.add(journal)
    passed = grade["groups_passed"]
    require(
        cursor == 330
        and grade["schema"] == GRADE
        and grade["original_plan_sha256"] == A1_PINS["original_plan_sha256"]
        and type(grade["original_attempts"]) is int
        and grade["original_attempts"] == 164
        and type(grade["continuation_attempts"]) is int
        and grade["continuation_attempts"] == 166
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
        and math.isclose(
            grade["wilson_lower_95"], base._wilson(passed, 110), abs_tol=1e-9, rel_tol=0
        )
        and base._wilson(passed, 110) >= 0.95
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
        "Formal continuation gate not met",
    )
    base.verify_source_resources()
    target = {
        "revision": m["head"],
        "profile": m["native_profile"],
        "adapter_sha256": base.ADAPTER_SHA,
        "scope_limit": base.SCOPE_LIMIT,
        "scope": base.SCOPE,
    }
    row = {
        "model": m["native_profile"]["model_id"],
        "artifact": {"kind": "declared_runtime", "sha256": h(target), "revision": m["head"]},
        "role": base.ROLE,
        "specialization": base.SPECIALIZATION,
        "difficulty": "standard",
        "scope": "Controlled typed lexical/voice/order plan selection; independently reviewed safe typed frames only",
        "qualification_status": "offline_qualified",
        "case_count": 110,
        "passed": passed,
        "wilson_lower_95": grade["wilson_lower_95"],
        "target": 0.95,
        "suite_sha256": m["source_sha256"],
        "evidence_sha256": h(e),
        "runtime": {"target": target, "model_scope": base.SCOPE},
        "limitations": [
            "Creator-reviewed exact native model, fixed sampling, deterministic adapter and independently reviewed safe typed frames",
            "164 original attempts plus 166 untouched attempts; original hard resource stop preserved and fresh exact guarded admission separately signed",
            "Three attempts per independent source group, never 330 independent cases; no raw generation, human memorability or codec recovery",
            "Artifact-only observer signatures, no independent continuous live PID or live role authorization; official package is creator authenticity boundary",
        ],
        "source_sha256": base.SOURCE_PINS,
        "recorded": base._time(e["reviewed_at"]).date().isoformat(),
    }
    base.validate_catalogue({"schema": base.CATALOGUE_SCHEMA, "entries": [row]})
    return row
