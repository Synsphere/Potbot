# Provider outcome verification boundary (opt-in development only)

The standalone `potbot.models.provider_outcome_verification` module is a
verification-only boundary for the scoped action-state projection. It is
not an issuer, provider adapter, a production authority registration,
a replay ledger implementation, or a live route. No current provider
implements its interface. Reading a historical execution receipt, verifying
its native signature, obtaining login approval, completing a Cog or
receiving HTTP 200 does not establish an external outcome.

## Narrow independent host interface

The future host must supply an independently authenticated
`ExpectedActionScope` (workspace, principal, account, task revision, task
hash, operation reference, invocation), never fields selected by the model
or supplied in the evaluated context. `IndependentOutcomeAuthority` is
injected from trusted host configuration, not request data. It has four
required operations:

1. `lookup_admission(scope)` retrieves a trusted admission for the exact
   scope, independent provider/account and capability, trusted issuer
   fingerprint, unique admission and ledger IDs, and trusted registered
   type catalog. The new reserved outcome-specific Type
   `syn://type/scoped-provider-action-outcome` must actually be registered
   independently before use; no new trust pin, type enrollment or default
   policy is added by this patch.
2. `read_committed(admission)` reads the complete immutable authenticated
   ledger snapshot, in sequence order, including original literal payload,
   native public signature bundle, and raw provider-native readback bytes.
   Never choose a subset or construct ledger rows from model/context text.
3. `verify_native_readback(admission, record)` independently authenticates
   the actual native provider readback under the admitted account,
   operation capability and exact invocation. It returns a typed match of
   scope digest, admission, provider/capability/native receipt identity,
   source identity, raw bytes digest, observation time and verified meaning.
   The verifier compares the whole match rather than accepting an arbitrary
   success boolean. A future real provider adapter must obtain authoritative
   native account-scoped successful action confirmation or explicit
   provider rejection of this exact invocation. Missing, denied, unknown,
   ambiguous, failed and unavailable are not a negative outcome. No
   provider authenticity implementation exists in this patch.
4. `consume_verified(admission, records, now)` must atomically recheck the
   complete authenticated immutable ledger snapshot and consume the exact
   invocation along with all signer/request IDs under protected durable
   state, including concurrent/restarted processes. It must return True only
   on successful all-record acceptance; an unavailable or uncertain commit
   yields no binding. It must never retry an external action. The verified
   record identities include sequence, receipt UUID, signer pin, exact
   payload/readback/signature bundle digests. No production implementation
   exists; the current single-signature SQLite replay store is not by itself
   the required multi-record atomic custody check.

## Signed observation

Payload is bounded canonical UTF-8 JSON, schema
`potbot.scoped-provider-outcome-ledger/1`, with the exact scope, admission
and ledger IDs, monotonically ordered ledger sequence, distinct receipt UUID,
admitted provider and capability, distinct provider-native receipt ID, typed
source reference, exact raw readback SHA256, bounded observed_at Unix timestamp,
state (`verified` or `request_rejected` only), and literal excerpt. The excerpt
must be the exact canonical existing scoped-action observation object with
schema, state and all seven scope fields. Its original bytes are preserved.

Uses real existing public signature verification:
`VerificationPolicy` and `verify_signature_bundle_digest` with the
independently pinned issuer, workspace, domain `potbot.event.v2`, distinct
audience `potbot.scoped-provider-action-outcome`, registered exact outcome
Type and exact literal payload digest. Envelope request UUID must equal
the distinct ledger receipt UUID; observation must not postdate signature
or trusted verification time. Admission must be independent, and the
current trusted host clock must not be caller supplied. Exact provider
readback bytes must hash to the signed digest and have independent matching
provider-specific semantics. A signed trace with an old type or audience
is not an outcome.

All supplied records must pass before durable custody consumption. Duplicate
receipt/native IDs, malformed scope, reversed/duplicate sequence, stale or
future proof, altered content, wrong source, missing or mismatched provider
authentication, invalid signature, and incomplete/ambiguous replay/custody
are fenced. Only after atomic acceptance does the verifier construct
`VerifiedReceiptBinding` from the exact literal verified evidence. Distinct
contradictory genuinely authenticated records are retained together; the
existing scoped state projection returns conflicting rather than overwriting
one. Request_rejected is only rejection of this precise invocation, never
proof of global nonoccurrence.

Synthetic tests use existing public signature fixtures and explicit
in-memory authority doubles to exercise checks, not actual provider proof
or enrollment. The next real integration must implement and review one
provider-specific authoritative readback and durable scoped ledger/atomic
acceptance, and register issuer/type independently before any positive
production use. No default route, live connector, action call, signing
key access, production binding construction, or formal benchmark
qualification is included.
