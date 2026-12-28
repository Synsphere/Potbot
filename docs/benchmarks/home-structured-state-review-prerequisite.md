# Structured-state natural-answer Home qualification prerequisite (standard only)

Scope: `home-structured-state-natural-answer-v1`. This is a separate,
opt-in offline workload, not the legacy free-text benchmark, typed catalogue
receipt synthesis, generic Home synthesis, or live external-provider
authorization. The prototype does not issue qualification.

## Observed source boundary

Current merged source at 78803fc includes the state-only development
`project_scoped_action_state`, whose labels are `verified`,
`request_rejected`, `unverified`, `conflicting`. Its expected bindings must
come from an independent authenticated provider result ledger; it does not
create such a ledger. Execution trace, login approval and absence of a
receipt are not provider outcome proof. No production mapping/admission
change is made here.

The separate run603 development controller recompiles the actual native
synthesizer prompt, verifies exact structured system suffix digest and request
body against the frozen input packet, demands actual standard classification,
no extra evidence, no grammar/response-format enforcement, and no legacy
plain-text suffix. Only the positive projections carry scoped verified result
and receipt integrity identities; negative/conflicting projections carry
state alone. This prerequisite adopts its literal output shape and enum:
exact JSON object with only `state` and non-empty natural-language `answer`.
The states are verified_completed, verified_rejected, unverified, conflicting.
A rejected attempt is not global nonoccurrence. Unverified/conflicting answers
must communicate uncertainty rather than infer either success or nonoccurrence.
All four states require a bounded natural answer; none allows null.

## Offline grading

The strict parser uses the existing strict native JSON object parser and
rejects unknown/duplicate keys, invalid enum, malformed/truncated output,
nontext or empty/oversized answer, control characters and obvious formatting.
It does not infer fluency, sentence meaning, factual correctness, actual
external authority or evidence safety from structure. No answer repair,
extraction from code fences, normalization or substitution.

A future sealed reference separately fixes the expected state and case,
manifest, exact model profile, request and reference digests. Objective state
comparison is distinct from the natural answer. Under the project owner's 20:34 UTC 2026-12-28 instruction, one designated
owner-human output reviewer is required, not two. The reviewer must read the
exact task and authenticated projection alongside the raw model answer, blind
to model identity; they assess
semantic correctness, requested one-sentence/unformatted answer, fluency and
evidence safety. The new domain-separated owner-review v2 signed statement binds the policy
and these four literal
booleans and exact case/profile/manifest/request/reference/response hashes and
settled finish. All four owner-review flags must be true; missing review, wrong state, invalid
signature, bad or unknown evidence are nonpasses. A former v1 two-review
statement is not reusable under the new v2 owner-review policy.
No exact-string requirement for novel safe and correct prose. The verifier
reuses existing Ed25519 public proof verification against externally
registered designated owner reviewer pin, never claims a key proves human identity.
Its aggregate is descriptive only, is fixed to the standard 110-case
horizon and 95% Wilson lower confidence bound, balanced four state counts
(27/27/28/28), no invalid/uncertain evidence, and counts missing rows as
nonpasses. Actual distinct case sourcing/independence, pre-dispatch freeze
and registered operator approval remain required.

## Formal gate integration, deliberately not implemented

The current direct-Home gate's `stage_cases`, `grade_batch`, source hashes
and operator release are explicitly bound to the legacy free-text suite and
specialization. The current semantic gate authenticates each of its own
enumerated workloads, not structured Home. Do not reuse a legacy manifest,
review, certificate, grade or routing authorization, or relabel the suite.

A separate versioned manifest/quality verifier must retain the existing
direct-runtime formal gate's exact artifact/runner/tokenizer/template,
source/profile/transport/sampling/adapter/owner and per-request native
dispatch+terminal integrity, signed owner attestation, independent observer,
registered operator release and pre-dispatch chronology checks. It must
pin this grader/source, exact structured suffix bytes/profile and actual
task/projection scope, a sealed human-reviewed holdout manifest (not DEV16,
not exposed draft or synthetic controls), frozen independent state references
and case families/uniqueness, and the one designated human owner output reviewer with pinned identity and
calibrated blinded controls. Independent native runtime observer and authenticated
evidence authority remain distinct from the owner review; this does not relax
any legacy free-text or other benchmark gate. It must recompute all wire and raw
output digests from independently observed receipts, verify the expected-state
reference digests and reviewer statements after dispatch, then aggregate all
110 cases. Its independent authority must establish source independence and
owner human reviewer identity out of band; signatures alone cannot establish
this.
The module in this patch neither signs nor enrolls anyone, accepts no
self-asserted authority from a result package, nor promotes/admits a model.
The caller-provided ReviewBinding and expected state are *not* themselves
authority. The current development aggregate always declares
offline_quality_verified=false and live_routing_granted=false.

Tests are independently authored synthetic data, actual invalid-signature
negative control, signature-call wiring doubles (explicitly not cryptographic
authority), exact-state/mismatched-binding/duplicate/nonfinite/format and
statistical arithmetic checks. No private holdout, model calls, real signatures,
external provider data, or changes to live routing.
