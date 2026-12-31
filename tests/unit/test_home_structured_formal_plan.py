"""Synthetic-only predispatch protocol controls; no actual signer or holdout."""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import home_structured_formal_plan as f
from tests.unit.test_home_direct_qualification import pure_profile

NOW = datetime(2026, 12, 28, 21, 0, tzinfo=UTC)


def scope(i=1):
    return {
        "invocation_id": f"synthetic-{i}",
        "operation": "publish",
        "object": f"fixture object {i}",
        "account": "fixture-account",
        "revision": i,
    }


def receipt(s, rid="a", outcome="completed", prior=None, **changes):
    data = {
        "receipt_id": rid,
        "scope": s,
        "signer_authority": "trusted",
        "integrity": "verified",
        "terminal_status": "completed" if outcome == "completed" else "rejected",
        "outcome": outcome,
        "supersedes_receipt_id": prior,
    }
    return {**data, **changes}


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("none", "unverified"),
        ("ok", "verified_completed"),
        ("reject", "verified_rejected"),
        ("conflict", "conflicting"),
        ("wrong", "unverified"),
        ("foreign", "unverified"),
        ("invalid", "unverified"),
        ("pending", "unverified"),
        ("supersede", "verified_completed"),
        ("cycle", "unverified"),
        ("fork", "unverified"),
        ("broken", "unverified"),
    ],
)
def test_scope_projection(kind, expected):
    s = scope()
    ok = receipt(s)
    no = receipt(s, "b", "rejected_before_effect")
    rows = {
        "none": [],
        "ok": [ok],
        "reject": [no],
        "conflict": [ok, no],
        "wrong": [ok, receipt(scope(9), "b")],
        "foreign": [ok, receipt(s, "b", signer_authority="foreign")],
        "invalid": [receipt(s, integrity="invalid")],
        "pending": [receipt(s, terminal_status="nonterminal")],
        "supersede": [no, receipt(s, "a", prior="b")],
        "cycle": [receipt(s, "a", prior="b"), receipt(s, "b", prior="a")],
        "fork": [ok, receipt(s, "b", prior="a"), receipt(s, "c", prior="a")],
        "broken": [receipt(s, prior="missing")],
    }[kind]
    result = f.project_fixture_receipts(s, rows)
    assert result["state"] == expected
    if expected in ("unverified", "conflicting"):
        assert set(result) == {"state"}


def test_missing_observed_binding_is_unverified():
    target = scope()
    for field in ("invocation_id", "operation", "object", "account", "revision"):
        partial = {**target, field: None}
        assert f.project_fixture_receipts(target, [receipt(partial)]) == {"state": "unverified"}


def test_unconstrained_task_not_borrowed_from_receipt():
    s = {**scope(), "revision": None, "account": None}
    p = f.project_fixture_receipts(s, [receipt(s)])
    assert (
        p["state"] == "verified_completed"
        and "revision" not in p["scope"]
        and "account" not in p["scope"]
    )
    assert "revision" not in f._task(s) and "account" not in f._task(s)
    assert f.project_fixture_receipts(scope(), [receipt(s)]) == {"state": "unverified"}


def fixtures():
    maps = []
    refs = []
    validations = []
    proofs = []
    states = ("verified_completed", "verified_rejected", "unverified", "conflicting")
    for i in range(f.HORIZON):
        s = scope(i)
        state = states[i % 4]
        rows = {
            "verified_completed": [receipt(s)],
            "verified_rejected": [receipt(s, outcome="rejected_before_effect")],
            "unverified": [],
            "conflicting": [receipt(s), receipt(s, "b", "rejected_before_effect")],
        }[state]
        cid = f"arithmetic-fixture-{i:03}"
        m = {
            "schema": f.NORMALIZATION,
            "draft_id": cid,
            "source_case_sha256": content_hash({"fixture": i}),
            "source_family_id": f"family-{i}",
            "source_family_sha256": content_hash({"family": i}),
            "requested_scope": s,
            "receipts": rows,
            "mapping_status": "resolved",
        }
        r = {
            "draft_id": cid,
            "source_case_sha256": m["source_case_sha256"],
            "expected_state": state,
            "required_facts_sha256": content_hash({"facts": i}),
        }
        v = {
            "schema": f.VALIDATION,
            "draft_id": cid,
            "source_case_sha256": m["source_case_sha256"],
            "mapping_sha256": content_hash(m),
            "reference_sha256": content_hash(r),
            "method": "owner_manual" if i < f.MANUAL_CASES else "objective_typed",
            "proof_sha256": content_hash({"arithmetic-only-not-owner-approval": i}),
        }
        a = {
            "draft_id": cid,
            "source_case_sha256": m["source_case_sha256"],
            "source_family_sha256": m["source_family_sha256"],
            "mapping_sha256": content_hash(m),
            "reference_sha256": content_hash(r),
            "raw_observations_sha256": content_hash({"fixture": i}),
            "source_mapping_sha256": content_hash({"adapter-source-mapping": i}),
            "mapping_status": "resolved",
            "validation_record_sha256": content_hash(v),
        }
        maps.append(m)
        refs.append(r)
        validations.append(v)
        proofs.append(a)
    audit = {
        "schema": f.ADAPTER_AUDIT,
        "queue_sha256": "a" * 64,
        "sealed_key_sha256": "b" * 64,
        "mapping_sha256": content_hash(maps),
        "reference_sha256": content_hash(refs),
        "adapter_source_sha256": "c" * 64,
        "owner_manual_case_ids": [m["draft_id"] for m in maps[: f.MANUAL_CASES]],
        "rows": proofs,
    }
    p = {
        "schema": f.PROFILE,
        "base_native_profile": pure_profile(),
        "system_suffix_sha256": f.SUFFIX_SHA,
    }
    return p, maps, refs, validations, audit


def plan(data):
    p, m, r, v, a = data
    return f.prepare_manifest(
        p,
        m,
        r,
        v,
        source_revision="a" * 40,
        run_nonce="d" * 64,
        queue_sha256="a" * 64,
        sealed_key_sha256="b" * 64,
        adapter_audit=a,
    )


def test_frozen_objective_fast_path_no_answer_repair():
    s = scope()
    rows = [receipt(s)]
    forms = f.frozen_objective_forms(s, rows)
    h = content_hash(forms)
    assert len(forms) == 1
    result = f.objective_answer_grade(
        s,
        rows,
        json.dumps({"state": "verified_completed", "answer": forms[0]}),
        "stop",
        frozen_forms_sha256=h,
    )
    assert result == "objective_exact_pass"
    novel = f.objective_answer_grade(
        s,
        rows,
        json.dumps({"state": "verified_completed", "answer": "It is done."}),
        "stop",
        frozen_forms_sha256=h,
    )
    assert novel == "needs_owner_review"
    wrong = f.objective_answer_grade(
        s,
        rows,
        json.dumps({"state": "unverified", "answer": forms[0]}),
        "stop",
        frozen_forms_sha256=h,
    )
    assert wrong == "reject_structure_or_state"
    with pytest.raises(InvalidInputError, match="Frozen"):
        f.objective_answer_grade(
            s,
            rows,
            json.dumps({"state": "verified_completed", "answer": forms[0]}),
            "stop",
            frozen_forms_sha256="f" * 64,
        )


@pytest.mark.parametrize(("manual", "expected_valid"), [(39, True), (38, False)])
def test_exact_revised_case_does_not_inherit_manual_approval(manual, expected_valid):
    data = fixtures()
    _, maps, refs, validations, audit = data
    for i in range(manual, f.MANUAL_CASES):
        validations[i]["method"] = "objective_typed"
        audit["rows"][i]["validation_record_sha256"] = content_hash(validations[i])
    audit["owner_manual_case_ids"] = [m["draft_id"] for m in maps[:manual]]
    if expected_valid:
        manifest, _ = plan(data)
        assert manifest["validation_counts"] == {"owner_manual": 39, "objective_typed": 71}
    else:
        with pytest.raises(InvalidInputError, match="validation counts"):
            plan(data)


def test_complete_narrow_plan_no_gold_in_wire():
    m, w = plan(fixtures())
    assert m["validation_counts"] == {"owner_manual": 40, "objective_typed": 70}
    assert len(w) == 110 and sum(m["state_counts"].values()) == 110
    assert hashlib.sha256(f.SUFFIX.encode()).hexdigest() == f.SUFFIX_SHA
    for i, item in enumerate(w):
        assert m["plan"][i]["wire_sha256"] == hashlib.sha256(item["wire_json"].encode()).hexdigest()
        body = json.loads(item["wire_json"])
        assert body["messages"][0]["content"].endswith(f.SUFFIX)
        assert not body["messages"][0]["content"].endswith(f.PLAIN_ADDENDUM)
        assert (
            "expected_state" not in item["wire_json"]
            and "required_facts_sha256" not in item["wire_json"]
        )
        assert (
            "validation_record" not in item["wire_json"] and "owner_manual" not in item["wire_json"]
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "unresolved",
        "family",
        "family_id",
        "duplicate_proof",
        "state",
        "missing",
        "mismatched_validation",
        "audit",
        "profile",
    ],
)
def test_predispatch_mapping_rejections(mutation):
    data = fixtures()
    p, m, r, v, a = data
    if mutation == "unresolved":
        m[1]["mapping_status"] = "ambiguous"
    elif mutation == "family":
        m[1]["source_family_sha256"] = m[0]["source_family_sha256"]
    elif mutation == "family_id":
        m[1]["source_family_id"] = m[0]["source_family_id"]
    elif mutation == "duplicate_proof":
        v[1]["proof_sha256"] = v[0]["proof_sha256"]
    elif mutation == "state":
        r[1]["expected_state"] = "unverified"
    elif mutation == "missing":
        m.pop()
    elif mutation == "mismatched_validation":
        v[0]["reference_sha256"] = "f" * 64
    elif mutation == "audit":
        a["rows"][0]["raw_observations_sha256"] = "invalid"
    elif mutation == "profile":
        p["system_suffix_sha256"] = "a" * 64
    a["mapping_sha256"] = content_hash(m)
    a["reference_sha256"] = content_hash(r)
    with pytest.raises(InvalidInputError):
        plan(data)


def release_packets(manifest):
    mh = content_hash(manifest)
    trust = {
        "schema": f.AUTHORITY,
        "evidence_kind": "synthetic_test",
        "registered_owner_signer_sha256": "1" * 64,
        "registered_observer_signer_sha256": "2" * 64,
        "manifest_sha256": mh,
        "profile_sha256": manifest["profile_sha256"],
        "registered_at": (NOW - timedelta(hours=2)).isoformat(),
    }
    obs = {
        "schema": f.ATTESTATION,
        "trust_sha256": content_hash(trust),
        "manifest_sha256": mh,
        "profile_sha256": manifest["profile_sha256"],
        "observed_at": (NOW - timedelta(hours=1)).isoformat(),
        **{
            k: "3" * 64
            for k in (
                "owner_identity_sha256",
                "artifact_verification_sha256",
                "tokenizer_template_verification_sha256",
                "transport_verification_sha256",
                "native_owner_observation_sha256",
            )
        },
    }
    observer = {"statement": obs, "proof": {"identity": {}, "signature": ""}}
    release = {
        "schema": f.RELEASE,
        "trust_sha256": content_hash(trust),
        "manifest_sha256": mh,
        "profile_sha256": manifest["profile_sha256"],
        "adapter_audit_sha256": manifest["adapter_audit_sha256"],
        "validation_sha256": manifest["validation_sha256"],
        "validation_counts": manifest["validation_counts"],
        "observer_attestation_sha256": content_hash(observer),
        "review_policy": f.REVIEW_POLICY,
        "target_bps": 9500,
        "horizon": 110,
        "released_at": (NOW - timedelta(minutes=30)).isoformat(),
    }
    return trust, observer, {"statement": release, "proof": {"identity": {}, "signature": ""}}


def verify(m, data, packets):
    _, maps, refs, validations, audit = data
    return f.verify_predispatch_release(
        m,
        *packets,
        mapping_rows=maps,
        sealed_references=refs,
        validation_records=validations,
        adapter_audit=audit,
        now=NOW,
    )


def test_signature_wiring_never_grants_dispatch(monkeypatch):
    data = fixtures()
    m, _ = plan(data)
    packets = release_packets(m)
    called = []
    monkeypatch.setattr(f, "_verify", lambda proof, pin, msg, role: called.append((pin, msg)))
    result = verify(m, data, packets)
    assert [row[0] for row in called] == ["2" * 64, "1" * 64]
    assert result["signed_predispatch_bindings_verified"]
    assert not result["dispatch_authority_granted"] and not result["offline_quality_verified"]
    assert result["native_observation_post_dispatch_required"]


@pytest.mark.parametrize(
    "mutation",
    ["same_observer", "stale", "early_release", "wrong_count", "changed_wire", "changed_audit"],
)
def test_release_rejects_changed_authority(monkeypatch, mutation):
    data = fixtures()
    m, _ = plan(data)
    t, o, r = release_packets(m)
    monkeypatch.setattr(f, "_verify", lambda *args: None)  # binding wiring only
    if mutation == "same_observer":
        t["registered_observer_signer_sha256"] = t["registered_owner_signer_sha256"]
    elif mutation == "stale":
        t["registered_at"] = (NOW - timedelta(days=31)).isoformat()
    elif mutation == "early_release":
        r["statement"]["released_at"] = t["registered_at"]
    elif mutation == "wrong_count":
        r["statement"]["validation_counts"] = {"owner_manual": 110, "objective_typed": 0}
    elif mutation == "changed_wire":
        m = copy.deepcopy(m)
        m["plan"][0]["wire_sha256"] = "f" * 64
    elif mutation == "changed_audit":
        r["statement"]["adapter_audit_sha256"] = "f" * 64
    with pytest.raises(InvalidInputError):
        verify(m, data, (t, o, r))
