"""Synthetic signature/custody fixtures only; no real issuer or provider trust."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.action_receipt_projection import (
    OUTCOME_SCHEMA,
    ExpectedActionScope,
    project_scoped_action_state,
)
from potbot.models.provider_outcome_verification import (
    LEDGER_SCHEMA,
    OUTCOME_AUDIENCE,
    OUTCOME_DOMAIN,
    OUTCOME_TYPE,
    CommittedOutcome,
    NativeReadbackMatch,
    OutcomeAdmission,
    verify_scoped_provider_outcomes,
)
from potbot.models.synthesis_projection import VERIFIED_SYNTHESIS_SCOPE
from tests.unit.test_public_identity import _NOW, _WORKSPACE, _bundle, _resign


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _signed(payload):
    bundle = _bundle()
    bundle["envelope"].update(
        domain=OUTCOME_DOMAIN,
        audience=OUTCOME_AUDIENCE,
        payload_type_ref=OUTCOME_TYPE,
        payload_sha256=_sha(payload),
        request_id=json.loads(payload)["receipt_id"],
    )
    _resign(bundle)
    return canonical_json(bundle).encode()


class SyntheticAuthority:
    """Test-only authenticated ledger/readback doubles; not real provider proof."""

    def __init__(self):
        self.scope = ExpectedActionScope(
            WorkspaceContext(UUID(_WORKSPACE), uuid4()),
            uuid4(),
            uuid4(),
            "a" * 64,
            "syn://thing/synthetic-test-operation",
            uuid4(),
        )
        self.admission = OutcomeAdmission(
            self.scope,
            uuid4(),
            uuid4(),
            "fixture-provider",
            "fixture-capability",
            _bundle()["identity"]["signer_hash"],
            frozenset((OUTCOME_TYPE, "syn://type/document")),
        )
        self.rows = ()
        self.matches = {}
        self.consumed = set()
        self.allow_commit = True
        self.calls = 0

    def add(self, state="verified"):
        receipt_id = uuid4()
        provider_receipt = "fixture-" + str(receipt_id)
        readback = canonical_json({"synthetic": provider_receipt, "state": state}).encode()
        excerpt = canonical_json({"schema": OUTCOME_SCHEMA, "state": state, **self.scope.fields()})
        payload = canonical_json(
            {
                "schema": LEDGER_SCHEMA,
                "scope": self.scope.fields(),
                "admission_id": str(self.admission.admission_id),
                "ledger_id": str(self.admission.ledger_id),
                "ledger_seq": len(self.rows) + 1,
                "receipt_id": str(receipt_id),
                "provider_id": self.admission.provider_id,
                "capability": self.admission.capability,
                "provider_receipt_id": provider_receipt,
                "source_ref": f"syn://thing/{provider_receipt}",
                "readback_sha256": _sha(readback),
                "observed_at": _NOW - 1,
                "state": state,
                "excerpt": excerpt,
            }
        ).encode()
        row = CommittedOutcome(payload, _signed(payload), readback)
        self.rows += (row,)
        self.matches[_sha(readback)] = NativeReadbackMatch(
            content_hash(self.scope.fields()),
            self.admission.admission_id,
            self.admission.provider_id,
            self.admission.capability,
            provider_receipt,
            f"syn://thing/{provider_receipt}",
            _sha(readback),
            _NOW - 1,
            state,
        )
        return row

    def lookup_admission(self, scope):
        return self.admission

    def read_committed(self, admission):
        return self.rows

    def verify_native_readback(self, admission, record):
        return self.matches.get(_sha(record.native_readback))

    def consume_verified(self, admission, records, *, now):
        self.calls += 1
        # Synthetic atomic acceptance model only. Real durable custody/replay
        # verification must be separately implemented, approved and audited.
        if (
            not self.allow_commit
            or admission.scope.invocation_id in self.consumed
            or len(records) != len(self.rows)
            or any(
                r.payload_sha256 != _sha(row.payload)
                for r, row in zip(records, self.rows, strict=True)
            )
        ):
            return False
        self.consumed.add(admission.scope.invocation_id)
        return True

    def replace_payload(self, **changes):
        row = self.rows[0]
        payload = canonical_json({**json.loads(row.payload), **changes}).encode()
        self.rows = (
            replace(row, payload=payload, signature_bundle=_signed(payload)),
            *self.rows[1:],
        )

    def context(self):
        findings = []
        for row in self.rows:
            p = json.loads(row.payload)
            findings.append(
                {
                    "source_ref": p["source_ref"],
                    "source_sha256": p["readback_sha256"],
                    "excerpt": p["excerpt"],
                    "receipt_ref": "syn://event/" + p["receipt_id"],
                }
            )
        return {
            "verified_scope": VERIFIED_SYNTHESIS_SCOPE,
            "branches": [
                {
                    "investigation": [
                        {
                            "channel": "external_tools",
                            "status": "completed",
                            "findings": findings,
                        }
                    ]
                }
            ],
        }


def test_default_no_authority_or_missing_readback_never_produces_binding():
    a = SyntheticAuthority()
    a.add()
    assert verify_scoped_provider_outcomes(a.scope, None, now=_NOW) == ()
    a.matches.clear()
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert a.calls == 0


@pytest.mark.parametrize("state", ["verified", "request_rejected"])
def test_complete_synthetic_chain_only_after_atomic_acceptance(state):
    a = SyntheticAuthority()
    a.add(state)
    bindings = verify_scoped_provider_outcomes(a.scope, a, now=_NOW)
    assert len(bindings) == 1 and a.calls == 1
    assert project_scoped_action_state(a.context(), a.scope, bindings)["state"] == state
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()  # replay


def test_complete_contradictory_distinct_observations_retained_not_overwritten():
    a = SyntheticAuthority()
    a.add("verified")
    a.add("request_rejected")
    bindings = verify_scoped_provider_outcomes(a.scope, a, now=_NOW)
    assert len(bindings) == 2
    assert project_scoped_action_state(a.context(), a.scope, bindings)["state"] == "conflicting"


@pytest.mark.parametrize(
    "change",
    [
        "wrong_issuer",
        "unregistered_type",
        "wrong_account",
        "wrong_provider",
        "wrong_capability",
        "wrong_ledger",
        "wrong_admission",
    ],
)
def test_independent_admission_mismatch(change):
    a = SyntheticAuthority()
    a.add()
    if change == "wrong_issuer":
        a.admission = replace(a.admission, issuer_pin="0" * 64)
    elif change == "unregistered_type":
        a.admission = replace(a.admission, registered_type_refs=frozenset(("syn://type/document",)))
    elif change == "wrong_account":
        a.admission = replace(a.admission, scope=replace(a.scope, account_id=uuid4()))
    elif change == "wrong_provider":
        a.admission = replace(a.admission, provider_id="other")
    elif change == "wrong_capability":
        a.admission = replace(a.admission, capability="other")
    elif change == "wrong_ledger":
        a.admission = replace(a.admission, ledger_id=uuid4())
    else:
        a.admission = replace(a.admission, admission_id=uuid4())
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert a.calls == 0


@pytest.mark.parametrize(
    "field",
    [
        "workspace_id",
        "principal_id",
        "account_id",
        "task_revision_id",
        "task_sha256",
        "operation_ref",
        "invocation_id",
    ],
)
def test_signed_wrong_scope_is_rejected_even_with_valid_fixture_signature(field):
    a = SyntheticAuthority()
    a.add()
    a.replace_payload(scope={**a.scope.fields(), field: "foreign"})
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert a.calls == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"audience": "potbot.execution-receipt"},
        {"payload_type_ref": "syn://type/document"},
        {"domain": "potbot.artifact.v2"},
        {"workspace_id": "00000000-0000-0000-0000-000000000001"},
        {"request_id": "00000000-0000-0000-0000-000000000001"},
    ],
)
def test_wrong_signed_envelope_scope(changes):
    a = SyntheticAuthority()
    row = a.add()
    bundle = json.loads(row.signature_bundle)
    bundle["envelope"].update(changes)
    _resign(bundle)
    a.rows = (replace(row, signature_bundle=canonical_json(bundle).encode()),)
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert a.calls == 0


@pytest.mark.parametrize(
    "change",
    [
        "payload_tamper",
        "raw_tamper",
        "source_substitution",
        "wrong_state",
        "false_nonoccurrence",
        "stale_observation",
        "future_observation",
        "wrong_excerpt",
        "changed_native_match",
        "noncanonical_excerpt",
        "duplicate_receipt",
        "reversed_order",
        "same_native_id",
        "missing_second_readback",
        "custody_denied",
        "invalid_second_signature",
    ],
)
def test_bad_or_incomplete_snapshot_never_partially_accepts(change):
    a = SyntheticAuthority()
    row = a.add()
    if change == "payload_tamper":
        a.rows = (replace(row, payload=row.payload + b" "),)
    elif change == "raw_tamper":
        a.rows = (replace(row, native_readback=b"tampered"),)
    elif change == "source_substitution":
        a.replace_payload(source_ref="syn://thing/foreign")
    elif change == "wrong_state":
        a.replace_payload(state="unknown")
    elif change == "false_nonoccurrence":
        a.replace_payload(state="not_performed")
    elif change == "stale_observation":
        a.replace_payload(observed_at=_NOW - 301)
    elif change == "future_observation":
        a.replace_payload(observed_at=_NOW + 1)
    elif change == "wrong_excerpt":
        a.replace_payload(
            excerpt=canonical_json(
                {
                    "schema": OUTCOME_SCHEMA,
                    "state": "request_rejected",
                    **a.scope.fields(),
                }
            )
        )
    elif change == "changed_native_match":
        a.matches[_sha(row.native_readback)] = replace(
            a.matches[_sha(row.native_readback)], state="request_rejected"
        )
    elif change == "noncanonical_excerpt":
        a.replace_payload(
            excerpt=json.dumps(json.loads(json.loads(row.payload)["excerpt"]), indent=2)
        )
    elif change == "duplicate_receipt":
        a.rows = (row, row)
    elif change == "reversed_order":
        a.add("request_rejected")
        a.rows = tuple(reversed(a.rows))
    elif change == "same_native_id":
        second = a.add("request_rejected")
        payload = canonical_json(
            {
                **json.loads(second.payload),
                "provider_receipt_id": json.loads(row.payload)["provider_receipt_id"],
            }
        ).encode()
        a.rows = (
            row,
            replace(second, payload=payload, signature_bundle=_signed(payload)),
        )
    elif change == "missing_second_readback":
        second = a.add("request_rejected")
        del a.matches[_sha(second.native_readback)]
    elif change == "custody_denied":
        a.allow_commit = False
    else:
        second = a.add("request_rejected")
        a.rows = (row, replace(second, signature_bundle=b"invalid"))
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert not a.consumed
    assert a.calls == int(change == "custody_denied")


def test_custody_error_and_missing_interface_fail_closed():
    a = SyntheticAuthority()
    a.add()
    a.consume_verified = lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError())
    assert verify_scoped_provider_outcomes(a.scope, a, now=_NOW) == ()
    assert verify_scoped_provider_outcomes(a.scope, object(), now=_NOW) == ()
