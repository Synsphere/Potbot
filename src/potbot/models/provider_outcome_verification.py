"""Opt-in verifier for a separately registered and authenticated outcome source.

There is no issuer, provider adapter, admission registry, custody ledger or
production caller here. An authenticated host must supply the independent
authority interface; absent real native readback and atomic custody acceptance
the result is empty. An execution signature alone never proves an outcome.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from potbot.controller.reasoning_investigation import EvidenceFinding
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.action_receipt_projection import OUTCOME_SCHEMA, ExpectedActionScope
from potbot.models.native_results import strict_object
from potbot.models.typed_home_specialists import VerifiedReceiptBinding
from potbot.security.public import VerificationPolicy, verify_signature_bundle_digest

OUTCOME_TYPE = "syn://type/scoped-provider-action-outcome"
OUTCOME_AUDIENCE = "potbot.scoped-provider-action-outcome"
OUTCOME_DOMAIN = "potbot.event.v2"
LEDGER_SCHEMA = "potbot.scoped-provider-outcome-ledger/1"
MAX_PAYLOAD_BYTES = 8192
MAX_READBACK_BYTES = 65536
MAX_RECORDS = 64
MAX_AGE_SECONDS = 300
State = Literal["verified", "request_rejected"]


@dataclass(frozen=True, slots=True)
class OutcomeAdmission:
    """Returned only by independent host admission, not a request or model."""

    scope: ExpectedActionScope
    admission_id: UUID
    ledger_id: UUID
    provider_id: str
    capability: str
    issuer_pin: str
    registered_type_refs: frozenset[str]


@dataclass(frozen=True, slots=True)
class CommittedOutcome:
    """Actual immutable ledger bytes and independently obtained native readback."""

    payload: bytes
    signature_bundle: bytes
    native_readback: bytes


@dataclass(frozen=True, slots=True)
class NativeReadbackMatch:
    """Result of independent provider-specific authenticity/semantic verification.

    A future actual adapter must obtain authoritative provider-native readback
    under the admitted account/capability and compare it to this exact action.
    A HTTP status, execution trace, login, model claim or caller-provided object
    is not a substitute. This result is NOT itself a credential.
    """

    scope_sha256: str
    admission_id: UUID
    provider_id: str
    capability: str
    provider_receipt_id: str
    source_ref: str
    readback_sha256: str
    observed_at: int
    state: State


@dataclass(frozen=True, slots=True)
class VerifiedOutcomeIdentity:
    ledger_seq: int
    receipt_id: UUID
    signer_pin: str
    payload_sha256: str
    readback_sha256: str
    signature_bundle_sha256: str


class IndependentOutcomeAuthority(Protocol):
    """Trusted, host-injected dependencies, not public/prompt-supplied callbacks.

    Production implementations remain absent. lookup_admission must verify
    exact actor/account/task/operation/invocation and the registered provider,
    capability, issuer and outcome-specific Type from independently trusted
    policy. read_committed must return the whole immutable ledger snapshot in
    order, not a caller-selected subset. verify_native_readback independently
    authenticates the actual provider response and checks its meaning; no
    generic positive adapter is implemented here.

    consume_verified must atomically recheck the same complete authenticated
    ledger snapshot and consume this invocation plus every signer/request id
    under durable protected state (including concurrent/restarted processes).
    Return True only if all can be consumed together; on failure no bindings.
    Missing implementations, errors or uncertain commits fail closed. Never
    dispatch/retry the external action; this is a readback verification boundary.
    """

    def lookup_admission(self, scope: ExpectedActionScope) -> OutcomeAdmission | None: ...

    def read_committed(self, admission: OutcomeAdmission) -> tuple[CommittedOutcome, ...]: ...

    def verify_native_readback(
        self, admission: OutcomeAdmission, record: CommittedOutcome
    ) -> NativeReadbackMatch | None: ...

    def consume_verified(
        self,
        admission: OutcomeAdmission,
        records: tuple[VerifiedOutcomeIdentity, ...],
        *,
        now: int,
    ) -> bool: ...


def _token(value: object) -> bool:
    return (
        type(value) is str
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", value) is not None
    )


def _digest(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _verified_scoped_provider_findings(
    expected_scope: ExpectedActionScope,
    authority: IndependentOutcomeAuthority | None,
    *,
    now: int,
) -> tuple[EvidenceFinding, ...]:
    """Verify complete independently authenticated outcome snapshot, or abstain.

    Positive bindings are impossible without a trusted host authority providing
    real readback, separately scoped signature and atomic custody/replay proof.
    The caller must NOT supply authority from a request, a prompt or a model.
    This module neither enrolls an issuer nor authenticates provider response by
    itself; the unresolved real adapter/custody interface is intentionally
    required. No partial bindings escape if any record or acceptance fails.
    """
    if (
        type(expected_scope) is not ExpectedActionScope
        or authority is None
        or type(now) is not int
        or not 0 < now <= 2**53 - 1
    ):
        return ()
    try:
        scope = expected_scope.fields()
        admission = authority.lookup_admission(expected_scope)
        if (
            type(admission) is not OutcomeAdmission
            or admission.scope != expected_scope
            or type(admission.admission_id) is not UUID
            or type(admission.ledger_id) is not UUID
            or not _token(admission.provider_id)
            or not _token(admission.capability)
            or not _digest(admission.issuer_pin)
            or type(admission.registered_type_refs) is not frozenset
            or OUTCOME_TYPE not in admission.registered_type_refs
        ):
            return ()
        policy = VerificationPolicy(
            expected_signer_hash=admission.issuer_pin,
            audience=OUTCOME_AUDIENCE,
            workspace_id=scope["workspace_id"],
            domain=OUTCOME_DOMAIN,
            allowed_payload_type_refs=frozenset((OUTCOME_TYPE,)),
            known_type_refs=admission.registered_type_refs,
        )
        rows = authority.read_committed(admission)
        if type(rows) is not tuple or not 1 <= len(rows) <= MAX_RECORDS:
            return ()
        seen: set[UUID] = set()
        previous = 0
        verified: list[VerifiedOutcomeIdentity] = []
        pending: list[EvidenceFinding] = []
        native_ids: set[str] = set()
        scope_sha = content_hash(scope)
        for row in rows:
            if (
                type(row) is not CommittedOutcome
                or type(row.payload) is not bytes
                or not 1 <= len(row.payload) <= MAX_PAYLOAD_BYTES
                or type(row.signature_bundle) is not bytes
                or not 1 <= len(row.signature_bundle) <= MAX_READBACK_BYTES
                or type(row.native_readback) is not bytes
                or not 1 <= len(row.native_readback) <= MAX_READBACK_BYTES
            ):
                return ()
            payload = strict_object(
                row.payload.decode("utf-8", "strict"), maximum=MAX_PAYLOAD_BYTES
            )
            if (
                canonical_json(payload).encode("utf-8") != row.payload
                or set(payload)
                != {
                    "schema",
                    "scope",
                    "admission_id",
                    "ledger_id",
                    "ledger_seq",
                    "receipt_id",
                    "provider_id",
                    "capability",
                    "provider_receipt_id",
                    "source_ref",
                    "readback_sha256",
                    "observed_at",
                    "state",
                    "excerpt",
                }
                or payload["schema"] != LEDGER_SCHEMA
                or payload["scope"] != scope
                or payload["admission_id"] != str(admission.admission_id)
                or payload["ledger_id"] != str(admission.ledger_id)
                or payload["provider_id"] != admission.provider_id
                or payload["capability"] != admission.capability
                or not _token(payload["provider_receipt_id"])
                or payload["provider_receipt_id"] in native_ids
                or type(payload["state"]) is not str
                or payload["state"] not in ("verified", "request_rejected")
                or type(payload["ledger_seq"]) is not int
                or not previous < payload["ledger_seq"] <= 2**53 - 1
                or type(payload["observed_at"]) is not int
                or not now - MAX_AGE_SECONDS <= payload["observed_at"] <= now
                or payload["readback_sha256"] != _sha(row.native_readback)
            ):
                return ()
            receipt_id = UUID(payload["receipt_id"])
            if str(receipt_id) != payload["receipt_id"] or receipt_id in seen:
                return ()
            sig = verify_signature_bundle_digest(
                row.signature_bundle,
                _sha(row.payload),
                policy=policy,
                now=now,
            )
            if (
                sig.signer_hash != admission.issuer_pin
                or sig.payload_type_ref != OUTCOME_TYPE
                or sig.request_id != str(receipt_id)
                or not payload["observed_at"] <= sig.issued_at <= now
            ):
                return ()
            excerpt = payload["excerpt"]
            if type(excerpt) is not str:
                return ()
            literal = strict_object(excerpt, maximum=4096)
            if canonical_json(literal) != excerpt or literal != {
                "schema": OUTCOME_SCHEMA,
                "state": payload["state"],
                **scope,
            }:
                return ()
            finding = EvidenceFinding(
                source_ref=payload["source_ref"],
                source_sha256=payload["readback_sha256"],
                receipt_ref=f"syn://event/{receipt_id}",
                excerpt=excerpt,
            )
            match = authority.verify_native_readback(admission, row)
            if type(match) is not NativeReadbackMatch or match != NativeReadbackMatch(
                scope_sha,
                admission.admission_id,
                admission.provider_id,
                admission.capability,
                payload["provider_receipt_id"],
                finding.source_ref,
                finding.source_sha256,
                payload["observed_at"],
                payload["state"],
            ):
                return ()
            verified.append(
                VerifiedOutcomeIdentity(
                    payload["ledger_seq"],
                    receipt_id,
                    sig.signer_hash,
                    sig.payload_sha256,
                    finding.source_sha256,
                    _sha(row.signature_bundle),
                )
            )
            pending.append(finding)
            seen.add(receipt_id)
            native_ids.add(payload["provider_receipt_id"])
            previous = payload["ledger_seq"]
        if authority.consume_verified(admission, tuple(verified), now=now) is not True:
            return ()
        return tuple(pending)
    except Exception:  # noqa: BLE001 - third-party authority must fail closed
        # Unavailable, invalid, expired or ambiguous authenticated custody is
        # always unverified; do not expose private error/message details.
        return ()


def _binding_for_verified_finding(finding: EvidenceFinding) -> VerifiedReceiptBinding:
    """Bind literal finding bytes after independent snapshot verification only."""
    return VerifiedReceiptBinding(
        "external_tools",
        finding.receipt_ref,
        finding.source_ref,
        finding.source_sha256,
        _sha(finding.excerpt.encode("utf-8")),
    )


def verify_scoped_provider_outcomes(
    expected_scope: ExpectedActionScope,
    authority: IndependentOutcomeAuthority | None,
    *,
    now: int,
) -> tuple[VerifiedReceiptBinding, ...]:
    """Legacy binding-only API, with unchanged complete-snapshot custody check."""
    return tuple(
        _binding_for_verified_finding(finding)
        for finding in _verified_scoped_provider_findings(expected_scope, authority, now=now)
    )
