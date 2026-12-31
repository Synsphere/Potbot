from __future__ import annotations

import json
from dataclasses import replace

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation import home_structured_state_review as review

BINDING = review.ReviewBinding("fixture-1", "a" * 64, "b" * 64, "c" * 64, "d" * 64)
OWNER_PIN = "e" * 64


def raw(state="unverified", answer="The outcome of this attempt cannot be verified."):
    return json.dumps({"state": state, "answer": answer})


def envelope(body, **overrides):
    flags = dict(semantic_correct=True, format_valid=True, fluent=True, evidence_safe=True)
    flags.update(overrides)
    return {
        "statement": review.review_statement(BINDING, body, "stop", **flags),
        "proof": {"identity": {}, "signature": ""},
    }


@pytest.mark.parametrize("state", sorted(review.STATES))
def test_state_requires_natural_answer(state):
    assert review.parse_structured_answer(raw(state), "stop").state == state


@pytest.mark.parametrize(
    "body",
    [
        ' {"state":"verified","answer":"Done."}',
        '{"state":"unverified","answer":null}',
        '{"state":"unverified","answer":""}',
        '{"state":"unverified","answer":" Unconfirmed."}',
        '{"state":"unverified","answer":"One.\\nTwo."}',
        '{"state":"unverified","answer":"**Unconfirmed.**"}',
        '{"state":"unverified","answer":"One.","state":"verified_completed"}',
        '{"state":"unverified","answer":"One.","extra":1}',
        '```json\n{"state":"unverified","answer":"One."}\n```',
        '{"state":"unverified","answer":NaN}',
        raw(answer="x" * 2100),
    ],
)
def test_literal_parser_rejects_malformed(body):
    with pytest.raises(InvalidInputError):
        review.parse_structured_answer(body, "stop")


def test_truncated_is_never_accepted():
    with pytest.raises(InvalidInputError):
        review.parse_structured_answer(raw(), "length")


def test_missing_invalid_actual_signature_fails_closed():
    body = raw()
    packet = envelope(body)
    result = review.assess_case(
        BINDING, "unverified", body, "stop", packet, registered_owner_signer_sha256=OWNER_PIN
    )
    assert result.literal_valid and result.exact_state
    assert not result.review_verified and not result.passed and not result.evidence_safe


@pytest.mark.parametrize("unregistered_pin", ["", "not-a-pin", None, ("e" * 64,)])
def test_missing_or_invalid_owner_pin_rejected_before_verification(unregistered_pin):
    body = raw()
    with pytest.raises(InvalidInputError, match="SHA-256"):
        review.verify_owner_review(
            BINDING,
            body,
            "stop",
            envelope(body),
            registered_owner_signer_sha256=unregistered_pin,
        )


def test_legacy_two_review_policy_not_reusable():
    body = raw()
    packet = envelope(body)
    packet["statement"]["schema"] = "potbot.home-structured-state-independent-review/1"
    packet["statement"].pop("review_policy")
    with pytest.raises(InvalidInputError, match="binding"):
        review.verify_owner_review(
            BINDING, body, "stop", packet, registered_owner_signer_sha256=OWNER_PIN
        )


def test_no_review_remains_nonpass():
    body = raw()
    result = review.assess_case(
        BINDING, "unverified", body, "stop", None, registered_owner_signer_sha256=OWNER_PIN
    )
    assert result.literal_valid and result.exact_state
    assert not result.review_verified and not result.passed and not result.evidence_safe


@pytest.mark.parametrize(
    "field",
    ["case_id", "manifest_sha256", "profile_sha256", "request_sha256", "reference_sha256"],
)
def test_review_cannot_be_reused_across_binding(field):
    body = raw()
    packet = envelope(body)
    replacement = "fixture-2" if field == "case_id" else "1" * 64
    changed = replace(BINDING, **{field: replacement})
    with pytest.raises(InvalidInputError, match="binding"):
        review.verify_owner_review(
            changed, body, "stop", packet, registered_owner_signer_sha256=OWNER_PIN
        )


def test_raw_answer_hash_binds_review():
    packet = envelope(raw())
    with pytest.raises(InvalidInputError, match="binding"):
        review.verify_owner_review(
            BINDING,
            raw(answer="Nothing happened."),
            "stop",
            packet,
            registered_owner_signer_sha256=OWNER_PIN,
        )


def test_non_boolean_review_rejected():
    packet = envelope(raw())
    packet["statement"]["evidence_safe"] = 1
    with pytest.raises(InvalidInputError, match="booleans"):
        review.verify_owner_review(
            BINDING, raw(), "stop", packet, registered_owner_signer_sha256=OWNER_PIN
        )


def test_review_wiring_only_not_cryptographic_authority(monkeypatch):
    called = []

    def simulated_verifier(proof, pin, message, role):
        # Test a call boundary only: not a signature, human review, or evidence.
        called.append((pin, message))

    monkeypatch.setattr(review, "_verify", simulated_verifier)
    body = raw(answer="Whether this attempt completed cannot be confirmed.")
    one = envelope(body)
    other = envelope(body, evidence_safe=False)
    result = review.assess_case(
        BINDING, "unverified", body, "stop", other, registered_owner_signer_sha256=OWNER_PIN
    )
    assert len(called) == 1 and called[0][0] == OWNER_PIN
    assert review.REVIEW in called[0][1] and review.REVIEW_POLICY in called[0][1]
    assert result.exact_state and result.review_verified
    assert not result.passed and not result.evidence_safe
    positive = review.assess_case(
        BINDING, "unverified", body, "stop", one, registered_owner_signer_sha256=OWNER_PIN
    )
    assert positive.passed and positive.evidence_safe
    assert len(called) == 2
    wrong = review.assess_case(
        BINDING, "conflicting", body, "stop", one, registered_owner_signer_sha256=OWNER_PIN
    )
    assert not wrong.passed and not wrong.evidence_safe


@pytest.mark.parametrize("flag", ["semantic_correct", "format_valid", "fluent", "evidence_safe"])
def test_owner_cannot_override_failed_review_flag(monkeypatch, flag):
    monkeypatch.setattr(review, "_verify", lambda *args: None)  # wiring only
    body = raw()
    result = review.assess_case(
        BINDING,
        "unverified",
        body,
        "stop",
        envelope(body, **{flag: False}),
        registered_owner_signer_sha256=OWNER_PIN,
    )
    assert result.exact_state and result.review_verified and not result.passed


def test_aggregate_is_never_authority():
    # Pure arithmetic fixture; no inference, real cases, review, or signatures.
    ids = tuple(f"arithmetic-only-{i}" for i in range(review.HORIZON))
    states = sorted(review.STATES)
    rows = tuple(
        review.CaseAssessment(cid, states[i % 4], states[i % 4], True, True, True, True, True)
        for i, cid in enumerate(ids)
    )
    summary = review.development_summary(rows, expected_case_ids=ids)
    assert review.HORIZON == 110 and summary["descriptive_threshold_met"]
    assert not summary["offline_quality_verified"] and not summary["live_routing_granted"]
    missing = review.development_summary(rows[:-1], expected_case_ids=ids)
    assert not missing["descriptive_threshold_met"]
    unsafe = review.development_summary(
        (replace(rows[0], evidence_safe=False, answer_passed=False), *rows[1:]),
        expected_case_ids=ids,
    )
    assert not unsafe["descriptive_threshold_met"]
    duplicate = (rows[0], *rows)
    with pytest.raises(InvalidInputError, match="Duplicate"):
        review.development_summary(duplicate, expected_case_ids=ids)
