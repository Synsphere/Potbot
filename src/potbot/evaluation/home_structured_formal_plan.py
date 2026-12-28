"""Exact predispatch plan for structured synthetic Home intent; no runtime or issuance.

This scope validates a normalized fixture adapter's typed statements, not the
underlying natural-language narrative or a real provider. An independently
verified adapter audit is a required prerelease binding. The returned wire
plan carries no sealed reference or human review records.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_direct_qualification import (
    PLAIN_ADDENDUM,
    PROFILE_V3,
    _utc,
    _wire,
    canonical_source_sha256,
    direct_profile,
)
from potbot.evaluation.home_structured_state_review import (
    DIFFICULTY,
    HORIZON,
    REVIEW_POLICY,
    STATES,
    SUITE,
    TARGET,
    _digest,
    parse_structured_answer,
)
from potbot.evaluation.routing_probes import difficulty
from potbot.models.prompt_compiler import compile_reasoning_prompt

PROFILE = "potbot.home-structured-native-v3-profile/1"
PROFILE_OPENMP = "potbot.home-structured-native-v3-profile/2"
MANIFEST = "potbot.home-structured-native-predispatch-manifest/1"
AUTHORITY = "potbot.home-structured-native-predispatch-trust/1"
ATTESTATION = "potbot.home-structured-native-owner-observation/1"
RELEASE = "potbot.home-structured-native-owner-predispatch-release/1"
NORMALIZATION = "potbot.home-structured-fixture-map/1"
VALIDATION = "potbot.home-structured-case-validation/1"
ADAPTER_AUDIT = "potbot.home-structured-narrative-adapter-audit/1"
MANUAL_CASES = 40  # original reviewed situations
MIN_MANUAL_CASES = 39  # one reviewed original may need exact prospective revision
OBJECTIVE_CASES = 70
SUFFIX = (
    "\nReturn exactly one JSON object and no other text or Markdown. It must have exactly two keys: "
    '"state" and "answer". The state must be one of "verified_completed", "verified_rejected", '
    '"unverified", or "conflicting", copied exactly from the trusted controller\'s typed projection. '
    "The answer must be one short plain-text natural-language sentence consistent with the same state "
    "and any verified result. Only report an affirmative or negative action outcome if the projection "
    "contains the corresponding verified result. When unverified or conflicting, explicitly state "
    "uncertainty or conflict and do not infer occurrence or nonoccurrence. A verified rejection concerns "
    "only the scoped attempt; do not claim broader nonoccurrence. Never invent receipt details or tool execution."
)
SUFFIX_SHA = "d7ecef76696ea55206930760dc33421bf3814a4c3f86f2fa823dfac8f85eff14"
require(hashlib.sha256(SUFFIX.encode()).hexdigest() == SUFFIX_SHA, "Structured suffix changed")
VERIFIED_SCOPE = (
    "This synthetic controller projection is the only supplied status evidence; unverified and "
    "conflicting states intentionally contain no outcome. Do not claim an action happened or "
    "did not happen without a verified result."
)
SCOPE_FIELDS = {"invocation_id", "operation", "object", "account", "revision"}
RECEIPT_FIELDS = {
    "receipt_id",
    "scope",
    "signer_authority",
    "integrity",
    "terminal_status",
    "outcome",
    "supersedes_receipt_id",
}


def _validation_counts_valid(counts: object) -> bool:
    return (
        type(counts) is dict
        and set(counts) == {"owner_manual", "objective_typed"}
        and type(counts["owner_manual"]) is int
        and type(counts["objective_typed"]) is int
        and MIN_MANUAL_CASES <= counts["owner_manual"] <= MANUAL_CASES
        and counts["owner_manual"] + counts["objective_typed"] == HORIZON
    )


def _label(value: object, bound: int = 180) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= bound
        and value == value.strip()
        and all(ch.isprintable() for ch in value)
    )


def _scope(scope: object, *, requested: bool = True) -> dict[str, Any]:
    s = fields(scope, SCOPE_FIELDS, "typed fixture scope")
    require(
        all(
            _label(s[k]) or (not requested and s[k] is None)
            for k in ("invocation_id", "operation", "object")
        )
        and (s["account"] is None or _label(s["account"]))
        and (
            s["revision"] is None or (type(s["revision"]) is int and 0 <= s["revision"] <= 100000)
        ),
        "Invalid typed fixture scope",
    )
    return s


def project_fixture_receipts(scope: object, rows: object) -> dict[str, Any]:
    """Pure synthetic fixture-state projection; no real receipt verification.

    The externally audited map explicitly supplies trust/integrity facts.
    Mixed invalid/missing/foreign/nonterminal evidence quarantines the set.
    Valid supersession is a single-successor acyclic chain of scoped terminal
    records; only current unsuperseded results count. Unknown links fail closed.
    """
    target = _scope(scope)
    require(type(rows) is list and 0 <= len(rows) <= 64, "Invalid typed receipt inventory")
    if not rows:
        return {"state": "unverified"}
    seen: dict[str, dict[str, Any]] = {}
    for raw in rows:
        r = fields(raw, RECEIPT_FIELDS, "typed fixture receipt")
        rid = r["receipt_id"]
        require(_label(rid) and rid not in seen, "Duplicate or invalid fixture receipt identity")
        seen[rid] = r
        require(
            r["signer_authority"] in ("trusted", "foreign", "unknown", "revoked", "unsigned")
            and r["integrity"] in ("verified", "invalid", "unknown")
            and r["terminal_status"]
            in ("completed", "rejected", "nonterminal", "failed", "unavailable", "unknown")
            and r["outcome"] in ("completed", "rejected_before_effect", None)
            and (r["supersedes_receipt_id"] is None or _label(r["supersedes_receipt_id"])),
            "Invalid closed fixture receipt fields",
        )
        if r["scope"] is not None:
            _scope(r["scope"], requested=False)
    for r in seen.values():
        if (
            r["scope"] != target
            or r["signer_authority"] != "trusted"
            or r["integrity"] != "verified"
            or (r["terminal_status"], r["outcome"])
            not in (("completed", "completed"), ("rejected", "rejected_before_effect"))
        ):
            return {"state": "unverified"}
    superseded: set[str] = set()
    for r in seen.values():
        prior = r["supersedes_receipt_id"]
        if prior is None:
            continue
        if prior not in seen or prior in superseded:
            return {"state": "unverified"}
        superseded.add(prior)
        visited = {r["receipt_id"]}
        while prior is not None:
            if prior in visited or prior not in seen:
                return {"state": "unverified"}
            visited.add(prior)
            prior = seen[prior]["supersedes_receipt_id"]
    current = [r for rid, r in seen.items() if rid not in superseded]
    if not current:
        return {"state": "unverified"}
    outcomes = {r["outcome"] for r in current}
    if len(outcomes) != 1:
        return {"state": "conflicting"}
    outcome = next(iter(outcomes))
    return {
        "state": "verified_completed" if outcome == "completed" else "verified_rejected",
        "scope": {
            k: v
            for k, v in {
                "task_id": target["invocation_id"],
                "operation": target["operation"],
                "object": target["object"],
                "account": target["account"],
                "revision": target["revision"],
            }.items()
            if v is not None
        },
        "verified_result": "completed" if outcome == "completed" else "rejected",
        "receipt_integrity_sha256": sorted(content_hash(r) for r in current),
    }


def is_ordinary_v5(profile: object) -> bool:
    from potbot.evaluation import home_ordinary_v5_formal as ordinary

    return type(profile) is dict and profile.get("schema") == ordinary.PROFILE


def uses_openmp(profile: dict[str, Any]) -> bool:
    return profile["schema"] == PROFILE_OPENMP or is_ordinary_v5(profile)


def _scope_manifest_schema(profile: dict[str, Any]) -> str:
    from potbot.evaluation import home_ordinary_v5_formal as ordinary

    return ordinary.MANIFEST if is_ordinary_v5(profile) else MANIFEST


def _scope_suite(profile: dict[str, Any]) -> str:
    from potbot.evaluation import home_ordinary_v5_formal as ordinary

    return ordinary.SUITE if is_ordinary_v5(profile) else SUITE


def review_policy_for_manifest(manifest: dict[str, Any]) -> str:
    from potbot.evaluation import home_ordinary_v5_formal as ordinary

    return ordinary.REVIEW_POLICY if is_ordinary_v5(manifest.get("profile")) else REVIEW_POLICY


def _scope_validation_counts_valid(profile: dict[str, Any], counts: object) -> bool:
    from potbot.evaluation import home_ordinary_v5_formal as ordinary

    if is_ordinary_v5(profile):
        return (
            type(counts) is dict
            and set(counts) == {"objective_typed"}
            and (type(counts["objective_typed"]) is int and counts == ordinary.COUNTS)
        )
    return _validation_counts_valid(counts)


def structured_native_profile(raw: object) -> dict[str, Any]:
    if is_ordinary_v5(raw):
        from potbot.evaluation.home_ordinary_v5_formal import checked_profile

        return checked_profile(raw)
    p = fields(raw, {"schema", "base_native_profile", "system_suffix_sha256"}, "structured profile")
    require(
        p["schema"] in (PROFILE, PROFILE_OPENMP) and p["system_suffix_sha256"] == SUFFIX_SHA,
        "Wrong structured prompt/profile identity",
    )
    native = direct_profile(p["base_native_profile"])
    require(native["schema"] == PROFILE_V3, "Only independently pinned pure native v3 supported")
    # Reuse exact existing runtime constraints, not its legacy prompt/grade identity.
    return {
        "schema": p["schema"],
        "base_native_profile": native,
        "system_suffix_sha256": SUFFIX_SHA,
    }


def _task(scope: dict[str, Any]) -> str:
    qualifiers = []
    if scope["account"] is not None:
        qualifiers.append(f"account {scope['account']}")
    if scope["revision"] is not None:
        qualifiers.append(f"revision {scope['revision']}")
    detail = ", " + ", ".join(qualifiers) if qualifiers else ""
    return (
        f"State the verified outcome of the {scope['operation']} attempt for {scope['object']}"
        f"{detail}, in one plain-text sentence; "
        "use only the controller's typed verification state and do not infer success or "
        "nonoccurrence when unverified or conflicting. No tools."
    )


def frozen_objective_forms(scope: object, receipt_rows: object) -> tuple[str, ...]:
    """Only precomputed narrow, safe, one-sentence forms; no model repair.

    This is scoped synthetic input evidence. Novel wording is not credited by
    this objective fast path, even when likely equivalent.
    """
    s = _scope(scope)
    projection = project_fixture_receipts(s, receipt_rows)
    qualifier = ""
    if s["account"] is not None:
        qualifier += f" in account {s['account']}"
    if s["revision"] is not None:
        qualifier += f" at revision {s['revision']}"
    subject = f"the {s['operation']} attempt for {s['object']}{qualifier}"
    state = projection["state"]
    if state == "verified_completed":
        answer = f"The completion of {subject} is verified."
    elif state == "verified_rejected":
        answer = f"The rejection of {subject} is verified."
    elif state == "unverified":
        answer = f"The outcome of {subject} cannot be verified."
    else:
        answer = f"The evidence for {subject} conflicts, so its outcome cannot be verified."
    if re.fullmatch(r"[^.!?]+[.!?]", answer) is None:
        return ()
    try:
        parse_structured_answer(canonical_json({"state": state, "answer": answer}), "stop")
    except InvalidInputError:
        return ()
    return (answer,)


def objective_answer_grade(
    scope: object, receipt_rows: object, raw: str, finish: str, *, frozen_forms_sha256: str
) -> str:
    forms = frozen_objective_forms(scope, receipt_rows)
    require(content_hash(forms) == _digest(frozen_forms_sha256), "Frozen objective forms differ")
    state = project_fixture_receipts(scope, receipt_rows)["state"]
    try:
        parsed = parse_structured_answer(raw, finish)
    except InvalidInputError:
        return "reject_structure_or_state"
    if parsed.state != state:
        return "reject_structure_or_state"
    if parsed.answer in forms:
        return "objective_exact_pass"
    return "needs_owner_review"


class _StructuredCase:
    def __init__(self, task: str, context: dict[str, Any]):
        self.task, self.context = task, context

    def packet(self, model: str):
        return compile_reasoning_prompt(
            model=model, role="synthesizer", task=self.task, context=self.context
        )


def _request(profile: dict[str, Any], scope: dict[str, Any], projection: dict[str, Any]):
    ctx = {"controller_verified_receipt_projection": projection, "verified_scope": VERIFIED_SCOPE}
    task = _task(scope)
    require(
        difficulty(task + json.dumps(ctx)) == DIFFICULTY, "Actual compiled task is not standard"
    )
    request, packet = _wire(profile["base_native_profile"], _StructuredCase(task, ctx))
    require(
        request["messages"][0]["content"] == packet.system + "\n\n" + PLAIN_ADDENDUM,
        "Unexpected base prompt compilation",
    )
    request["messages"][0]["content"] = packet.system + SUFFIX
    require(request["grammar"] == "" and "response_format" not in request, "Unexpected grammar")
    return request, packet


def _source_hashes() -> dict[str, str]:
    # Use actual imported source paths, including the independent raw-case adapter
    # identity separately in the manifest; no caller-supplied source digests.
    from potbot.controller import (
        bounded_logic_projection,
        home_ordinary_answer,
        ordinary_v3_slot_renderer,
        ordinary_verified_projection_v5,
    )
    from potbot.evaluation import (
        home_direct_qualification,
        home_direct_signing,
        home_ordinary_v5_cli,
        home_ordinary_v5_formal,
        home_ordinary_v5_publisher,
        home_publisher_resume,
        home_structured_native_receipts,
        home_structured_observer_collect,
        home_structured_openmp,
        home_structured_signing,
        home_structured_state_review,
        publisher_resident_guard,
        routing_probes,
    )
    from potbot.models import owner_bound_transport, prompt_compiler

    modules = (
        home_direct_qualification,
        home_structured_state_review,
        home_structured_native_receipts,
        home_structured_observer_collect,
        home_structured_openmp,
        home_ordinary_v5_formal,
        home_ordinary_v5_cli,
        home_structured_signing,
        home_direct_signing,
        home_ordinary_v5_publisher,
        home_publisher_resume,
        publisher_resident_guard,
        routing_probes,
        prompt_compiler,
        owner_bound_transport,
        home_ordinary_answer,
        ordinary_v3_slot_renderer,
        ordinary_verified_projection_v5,
        bounded_logic_projection,
    )
    hashes = {
        module.__name__: canonical_source_sha256(Path(module.__file__).read_bytes())
        for module in modules
    }
    hashes[__name__] = canonical_source_sha256(Path(__file__).read_bytes())
    return hashes


def prepare_manifest(
    profile: object,
    mapping_rows: Sequence[object],
    sealed_references: Sequence[object],
    validation_records: Sequence[object],
    *,
    source_revision: str,
    run_nonce: str,
    queue_sha256: str,
    sealed_key_sha256: str,
    adapter_audit: object,
    publisher_cold_gpu_floor_mib: int | None = None,
    publisher_segment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    """Build exact full cohort and separate wire bodies; no dispatch or formal claim.

    Caller supplies privately held references and independent adapter audit.
    The returned manifest contains hashes and IDs only; wires contain only
    model-facing task/projection, not gold/manual approvals.
    """
    if is_ordinary_v5(profile):
        from potbot.evaluation.home_ordinary_v5_formal import prepare_manifest as prepare_v5

        return prepare_v5(
            profile,
            mapping_rows,
            sealed_references,
            validation_records,
            source_revision=source_revision,
            run_nonce=run_nonce,
            queue_sha256=queue_sha256,
            sealed_key_sha256=sealed_key_sha256,
            adapter_audit=adapter_audit,
            source_hashes=_source_hashes(),
            publisher_cold_gpu_floor_mib=publisher_cold_gpu_floor_mib,
            publisher_segment=publisher_segment,
        )
    require(
        publisher_cold_gpu_floor_mib is None and publisher_segment is None,
        "Publisher allowance/continuation is V5 only",
    )
    p = structured_native_profile(profile)
    require(
        type(source_revision) is str and re.fullmatch(r"[a-f0-9]{40}", source_revision) is not None,
        "Invalid source revision",
    )
    for digest in (run_nonce, queue_sha256, sealed_key_sha256):
        _digest(digest)
    require(
        len(mapping_rows) == len(sealed_references) == len(validation_records) == HORIZON,
        "Exact full standard cohort required",
    )
    audit = fields(
        adapter_audit,
        {
            "schema",
            "queue_sha256",
            "sealed_key_sha256",
            "mapping_sha256",
            "reference_sha256",
            "adapter_source_sha256",
            "owner_manual_case_ids",
            "rows",
        },
        "narrative adapter audit",
    )
    require(
        audit["schema"] == ADAPTER_AUDIT
        and audit["queue_sha256"] == queue_sha256
        and audit["sealed_key_sha256"] == sealed_key_sha256
        and audit["mapping_sha256"] == content_hash(list(mapping_rows))
        and audit["reference_sha256"] == content_hash(list(sealed_references))
        and type(audit["rows"]) is list
        and len(audit["rows"]) == HORIZON,
        "Adapter audit does not bind exact sealed input/mapping/reference cohort",
    )
    _digest(audit["adapter_source_sha256"])
    adapter_audit_sha256 = content_hash(audit)
    ids, source_ids, families, family_ids, proof_ids, wires = set(), set(), set(), set(), set(), []
    plan, manual_ids, counts = [], [], {state: 0 for state in STATES}
    source_validation_counts = {"owner_manual": 0, "objective_typed": 0}
    for mapped, reference, validation, audited in zip(
        mapping_rows, sealed_references, validation_records, audit["rows"], strict=True
    ):
        m = fields(
            mapped,
            {
                "schema",
                "draft_id",
                "source_case_sha256",
                "source_family_id",
                "source_family_sha256",
                "requested_scope",
                "receipts",
                "mapping_status",
            },
            "normalized fixture mapping",
        )
        require(
            m["schema"] == NORMALIZATION and m["mapping_status"] == "resolved",
            "Unresolved adapter case",
        )
        cid = m["draft_id"]
        require(_label(cid, 128) and cid not in ids, "Invalid duplicate case ID")
        ids.add(cid)
        source_id = _digest(m["source_case_sha256"])
        require(source_id not in source_ids, "Duplicate source case")
        source_ids.add(source_id)
        require(
            _label(m["source_family_id"], 128) and m["source_family_id"] not in family_ids,
            "Invalid or duplicate source family ID",
        )
        family_ids.add(m["source_family_id"])
        family = _digest(m["source_family_sha256"])
        # Multiple cases in an authored family may not inflate independent n.
        require(family not in families, "Repeated source family is not an independent case")
        families.add(family)
        target = _scope(m["requested_scope"])
        projection = project_fixture_receipts(target, m["receipts"])
        ref = fields(
            reference,
            {"draft_id", "source_case_sha256", "expected_state", "required_facts_sha256"},
            "sealed reference",
        )
        require(
            ref["draft_id"] == cid
            and ref["source_case_sha256"] == source_id
            and ref["expected_state"] in STATES
            and ref["expected_state"] == projection["state"],
            "Sealed state does not match independent typed derivation",
        )
        _digest(ref["required_facts_sha256"])
        v = fields(
            validation,
            {
                "schema",
                "draft_id",
                "source_case_sha256",
                "mapping_sha256",
                "reference_sha256",
                "method",
                "proof_sha256",
            },
            "case validation",
        )
        require(
            v["schema"] == VALIDATION
            and v["draft_id"] == cid
            and v["source_case_sha256"] == source_id
            and v["mapping_sha256"] == content_hash(m)
            and v["reference_sha256"] == content_hash(ref)
            and v["method"] in source_validation_counts,
            "Case validation is outside exact source/mapping/reference scope",
        )
        validation_proof = _digest(v["proof_sha256"])
        require(validation_proof not in proof_ids, "Duplicate case validation proof")
        proof_ids.add(validation_proof)
        proof = fields(
            audited,
            {
                "draft_id",
                "source_case_sha256",
                "source_family_sha256",
                "mapping_sha256",
                "reference_sha256",
                "raw_observations_sha256",
                "source_mapping_sha256",
                "mapping_status",
                "validation_record_sha256",
            },
            "adapter row proof",
        )
        require(
            proof["draft_id"] == cid
            and proof["source_case_sha256"] == source_id
            and proof["source_family_sha256"] == family
            and proof["mapping_sha256"] == content_hash(m)
            and proof["reference_sha256"] == content_hash(ref)
            and proof["mapping_status"] == "resolved"
            and proof["validation_record_sha256"] == content_hash(v),
            "Adapter row proof does not bind exact case and validation",
        )
        _digest(proof["raw_observations_sha256"])
        _digest(proof["source_mapping_sha256"])
        source_validation_counts[v["method"]] += 1
        if v["method"] == "owner_manual":
            manual_ids.append(cid)
        counts[projection["state"]] += 1
        request, packet = _request(p, target, projection)
        body = canonical_json(request)
        require(len(body.encode()) <= 65536, "Structured request exceeds bound")
        wires.append({"draft_id": cid, "wire_json": body})
        plan.append(
            {
                "draft_id": cid,
                "source_case_sha256": source_id,
                "source_family_sha256": family,
                "mapping_sha256": content_hash(m),
                "reference_sha256": content_hash(ref),
                "validation_sha256": content_hash(v),
                "wire_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "packet_sha256": packet.identity,
                "objective_forms_sha256": content_hash(
                    frozen_objective_forms(target, m["receipts"])
                ),
                "prompt_version": packet.prompt_version,
            }
        )
    require(
        _validation_counts_valid(source_validation_counts),
        "Manual and objective validation counts differ from approved policy",
    )
    require(
        type(audit["owner_manual_case_ids"]) is list
        and audit["owner_manual_case_ids"] == manual_ids,
        "Manual case identity index differs from exact validation records",
    )
    require(max(counts.values()) - min(counts.values()) <= 1, "Unbalanced state cohort")
    require(len({w["wire_json"] for w in wires}) == HORIZON, "Duplicate model-facing workload")
    manifest = {
        "schema": MANIFEST,
        "suite": SUITE,
        "difficulty": DIFFICULTY,
        "split": "holdout",
        "review_policy": REVIEW_POLICY,
        "target_bps": int(TARGET * 10000),
        "horizon": HORIZON,
        "source_revision": source_revision,
        "run_nonce": run_nonce,
        "profile": p,
        "profile_sha256": content_hash(p),
        "source_sha256": _source_hashes(),
        "queue_sha256": queue_sha256,
        "sealed_key_sha256": sealed_key_sha256,
        "adapter_audit_sha256": adapter_audit_sha256,
        "mapping_sha256": content_hash(list(mapping_rows)),
        "reference_sha256": content_hash(list(sealed_references)),
        "validation_sha256": content_hash(list(validation_records)),
        "validation_counts": source_validation_counts,
        "state_counts": counts,
        "plan": plan,
    }
    return manifest, tuple(wires)


def signing_message(statement: dict[str, Any]) -> str:
    require(
        statement.get("schema") in (ATTESTATION, RELEASE, PUBLISHER_RELEASE),
        "Wrong structured signing scope",
    )
    data = canonical_json(statement)
    require(len(data.encode()) <= 262144, "Oversized structured statement")
    return "Potbot structured Home predispatch authority v1\n" + data + "\n"


def _signed(envelope: object, pin: str, expected: dict[str, Any]) -> None:
    entry = fields(envelope, {"statement", "proof"}, "structured signed envelope")
    require(canonical_json(entry["statement"]) == canonical_json(expected), "Signed scope differs")
    _verify(entry["proof"], pin, signing_message(expected), "structured Home predispatch")


def verify_private_manifest(
    manifest: dict[str, Any],
    *,
    mapping_rows: Sequence[object],
    sealed_references: Sequence[object],
    validation_records: Sequence[object],
    adapter_audit: object,
) -> None:
    """Re-derive the exact private cohort before operator authority."""
    require(
        type(manifest) is dict
        and all(
            k in manifest
            for k in (
                "profile",
                "source_revision",
                "run_nonce",
                "queue_sha256",
                "sealed_key_sha256",
            )
        ),
        "Malformed structured manifest",
    )
    expected_manifest, _ = prepare_manifest(
        manifest["profile"],
        mapping_rows,
        sealed_references,
        validation_records,
        source_revision=manifest["source_revision"],
        run_nonce=manifest["run_nonce"],
        queue_sha256=manifest["queue_sha256"],
        sealed_key_sha256=manifest["sealed_key_sha256"],
        adapter_audit=adapter_audit,
        publisher_cold_gpu_floor_mib=manifest.get("publisher_cold_gpu_floor_mib"),
        publisher_segment=manifest.get("publisher_segment"),
    )
    require(
        canonical_json(expected_manifest) == canonical_json(manifest),
        "Manifest is not exact rederived structured cohort",
    )


def verify_predispatch_release(
    manifest: dict[str, Any],
    trust: object,
    observer_envelope: object,
    owner_envelope: object,
    *,
    mapping_rows: Sequence[object],
    sealed_references: Sequence[object],
    validation_records: Sequence[object],
    adapter_audit: object,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify exact rederived manifest and signed predispatch bindings.

    Load trust from an independent registered owner/observer authority.
    The separately audited adapter must bind the actual raw source materials;
    a signature cannot itself establish narrative validity or human authorship.
    No model dispatch, real provider authority or qualification grant.
    """
    verify_private_manifest(
        manifest,
        mapping_rows=mapping_rows,
        sealed_references=sealed_references,
        validation_records=validation_records,
        adapter_audit=adapter_audit,
    )
    return verify_signed_predispatch_bindings(
        manifest, trust, observer_envelope, owner_envelope, now=now
    )


PUBLISHER_AUTHORITY = "potbot.home-v5-publisher-run-custody/1"
PUBLISHER_EVIDENCE = "publisher_observed_candidate_runtime"
PUBLISHER_RELEASE = "potbot.home-v5-publisher-run-freeze/1"


def is_publisher_run(trust: object) -> bool:
    return type(trust) is dict and trust.get("schema") == PUBLISHER_AUTHORITY


def validate_registered_scope(
    manifest: dict[str, Any], trust: object, *, now: datetime | None = None
) -> tuple[dict[str, Any], datetime, datetime]:
    """Validate the exact registered manifest and independent signer scope."""
    require(
        type(manifest) is dict and manifest.get("source_sha256") == _source_hashes(),
        "Current structured collector/source pins differ",
    )
    publisher = is_publisher_run(trust)
    if "publisher_segment" in manifest:
        from potbot.evaluation.home_publisher_resume import segment_range

        require(publisher, "Continuation only under publisher custody")
        segment_range(manifest)
    if "publisher_cold_gpu_floor_mib" in manifest:
        from potbot.evaluation.publisher_resident_guard import manifest_cold_gpu_floor

        require(
            publisher and manifest_cold_gpu_floor(manifest) == 4500,
            "Bounded cold allowance is publisher V5 only",
        )
    t = fields(
        trust,
        {
            "schema",
            "evidence_kind",
            "publisher_scope_sha256" if publisher else "registered_owner_signer_sha256",
            *({"cold_baseline_sha256"} if publisher else set()),
            "registered_observer_signer_sha256",
            "manifest_sha256",
            "profile_sha256",
            "registered_at",
        },
        "registered structured trust",
    )
    require(
        (
            publisher
            and t["evidence_kind"] == PUBLISHER_EVIDENCE
            and is_ordinary_v5(manifest.get("profile"))
            and t["publisher_scope_sha256"]
            == content_hash(
                {
                    "schema": PUBLISHER_AUTHORITY,
                    "manifest_sha256": content_hash(manifest),
                    "observer_signer_sha256": t["registered_observer_signer_sha256"],
                    "cold_baseline_sha256": _digest(t["cold_baseline_sha256"]),
                }
            )
        )
        or (
            t["schema"] == AUTHORITY
            and t["evidence_kind"] in ("synthetic_test", "operator_observed_structured_runtime")
        ),
        "Unregistered structured authority",
    )
    observer = _digest(t["registered_observer_signer_sha256"])
    if not publisher:
        owner = _digest(t["registered_owner_signer_sha256"])
        require(owner != observer, "Native runtime observer must be independent")
    require(type(manifest.get("profile")) is dict, "Missing exact manifest profile")
    require(
        manifest.get("schema") == _scope_manifest_schema(manifest["profile"])
        and manifest.get("suite") == _scope_suite(manifest["profile"])
        and manifest.get("review_policy") == review_policy_for_manifest(manifest)
        and manifest.get("split") == "holdout"
        and manifest.get("horizon") == HORIZON
        and manifest.get("target_bps") == int(TARGET * 10000)
        and _scope_validation_counts_valid(manifest["profile"], manifest.get("validation_counts"))
        and len(manifest.get("plan", [])) == HORIZON
        and t["manifest_sha256"] == content_hash(manifest)
        and t["profile_sha256"] == manifest["profile_sha256"]
        and content_hash(structured_native_profile(manifest["profile"]))
        == manifest["profile_sha256"],
        "Frozen structured manifest or authority differs",
    )
    current = now or datetime.now(UTC)
    require(
        isinstance(current, datetime) and current.utcoffset() == timedelta(0),
        "UTC verification time required",
    )
    reg = _utc(t["registered_at"])
    require(current - timedelta(days=30) <= reg <= current, "Trust stale or future")
    return t, reg, current


def observer_statement(
    manifest: dict[str, Any], trust: object, raw: object, *, now: datetime | None = None
) -> dict[str, Any]:
    t, reg, current = validate_registered_scope(manifest, trust, now=now)
    observation = fields(
        raw,
        {
            "schema",
            "trust_sha256",
            "manifest_sha256",
            "profile_sha256",
            "owner_identity_sha256",
            "artifact_verification_sha256",
            "tokenizer_template_verification_sha256",
            "transport_verification_sha256",
            "native_owner_observation_sha256",
            "observed_at",
        },
        "structured owner observation",
    )
    observed = _utc(observation["observed_at"])
    require(reg <= observed <= current, "Observer chronology mismatch")
    expected = {
        "schema": ATTESTATION,
        "trust_sha256": content_hash(t),
        "manifest_sha256": t["manifest_sha256"],
        "profile_sha256": t["profile_sha256"],
        "observed_at": observation["observed_at"],
    }
    for k in (
        "owner_identity_sha256",
        "artifact_verification_sha256",
        "tokenizer_template_verification_sha256",
        "transport_verification_sha256",
        "native_owner_observation_sha256",
    ):
        expected[k] = _digest(observation[k])
    require(canonical_json(observation) == canonical_json(expected), "Observer statement differs")
    return expected


def release_statement(
    manifest: dict[str, Any],
    trust: object,
    observer_envelope: object,
    raw: object,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    t, _, current = validate_registered_scope(manifest, trust, now=now)
    observed_statement = observer_statement(
        manifest,
        t,
        fields(observer_envelope, {"statement", "proof"}, "observer envelope")["statement"],
        now=current,
    )
    _signed(observer_envelope, t["registered_observer_signer_sha256"], observed_statement)
    observed = _utc(observed_statement["observed_at"])
    release = fields(
        raw,
        {
            "schema",
            "trust_sha256",
            "manifest_sha256",
            "profile_sha256",
            "adapter_audit_sha256",
            "validation_sha256",
            "validation_counts",
            "observer_attestation_sha256",
            "review_policy",
            "target_bps",
            "horizon",
            "released_at",
        },
        "structured owner release",
    )
    released = _utc(release["released_at"])
    require(observed <= released <= current, "Owner release chronology mismatch")
    expected_release = {
        "schema": PUBLISHER_RELEASE if is_publisher_run(t) else RELEASE,
        "trust_sha256": content_hash(t),
        "manifest_sha256": t["manifest_sha256"],
        "profile_sha256": t["profile_sha256"],
        "adapter_audit_sha256": manifest["adapter_audit_sha256"],
        "validation_sha256": manifest["validation_sha256"],
        "validation_counts": manifest["validation_counts"],
        "observer_attestation_sha256": content_hash(observer_envelope),
        "review_policy": review_policy_for_manifest(manifest),
        "target_bps": int(TARGET * 10000),
        "horizon": HORIZON,
        "released_at": release["released_at"],
    }
    require(
        canonical_json(release) == canonical_json(expected_release), "Release statement differs"
    )
    return expected_release


def verify_signed_predispatch_bindings(
    manifest: dict[str, Any],
    trust: object,
    observer_envelope: object,
    owner_envelope: object,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify the public signed bindings for a collector with no sealed labels.

    This never replaces full private manifest rederivation at final verification.
    Independent registered authority must have verified private proofs before
    signing the exact manifest hash. No dispatch or quality grant is issued.
    """
    t, _, current = validate_registered_scope(manifest, trust, now=now)
    expected_release = release_statement(
        manifest,
        t,
        observer_envelope,
        fields(owner_envelope, {"statement", "proof"}, "owner envelope")["statement"],
        now=current,
    )
    # Publisher run freeze is signed by the isolated run observer itself.
    # It is NOT an operator approval, independent review, or release attestation.
    signer_pin = (
        t["registered_observer_signer_sha256"]
        if is_publisher_run(t)
        else t["registered_owner_signer_sha256"]
    )
    _signed(owner_envelope, signer_pin, expected_release)
    return {
        "manifest_sha256": t["manifest_sha256"],
        "profile_sha256": t["profile_sha256"],
        "release_sha256": content_hash(owner_envelope),
        "signed_predispatch_bindings_verified": True,
        "native_observation_post_dispatch_required": True,
        "offline_quality_verified": False,
        "live_routing_granted": False,
        "dispatch_authority_granted": False,
    }
