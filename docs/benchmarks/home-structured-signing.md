# Separate structured Home authority custody

This command is limited to exact structured-state standard Home offline
qualification. It does not create keys, enroll an identity into a trust
service, launch a runtime, perform inference, issue a qualification receipt
or grant production routing. Do not use fixture secrets or legacy free-text
signatures. The registered record is held by independent reviewed custody,
not imported from an inference result.

## Stage 1: establish exact reviewed scope

After a genuine owned launch and independent actual proof capture, compute
the four actual runtime profile hashes. Static inventory, proposed values,
an unbound process or an unexpected child environment are not acceptable.
Freeze the manifest using the actual selected 110 unique standard cases,
private mappings/references/validation/adapter audit and current source.
Maintain exact 39/71 or 40/70 actual provenance, no fabricated owner review.
Keep all private files out of the model-facing wire directory.

Separate owner and independent observer custodians must first have their
own already-authorized encrypted Ed25519 key and verify each other's public
descriptor and fingerprint independently. The existing key custody tooling
can publish existing public identities. This structured tool never creates
a key. Use an owner-only reviewed absolute local private directory and
separate independent storage for observer key material.

Run the source module with real explicit paths (not illustrative placeholder
values) in an interactive terminal:

    python -m potbot.evaluation.home_structured_signing register-reviewed-scope --manifest MANIFEST --mapping PRIVATE_MAP --references PRIVATE_REFS --validation PRIVATE_VALIDATION --adapter-audit PRIVATE_AUDIT --runtime-proofs INITIAL_ACTUAL_PROOFS --owner-public OWNER_PUBLIC --observer-public OBSERVER_PUBLIC --owner-pin CHECKED_OWNER_SHA --observer-pin CHECKED_OBSERVER_SHA --output REGISTERED_SCOPE --reviewed-private-acl

This rederives the complete private manifest, checks distinct public pins
and actual proof content (no provisional static proof), previews the exact
profile/horizon/threshold/provenance and requires exact confirmation.
It writes only the local reviewed registration record; it cannot independently
establish identity custody or make a registration in any external authority.
Record and keep this trust in the separately reviewed registry/custody, not
alongside untrusted model output. Do not use a self-generated record as
proof that an independent custodian exists.

## Stage 2: independently observe, then approve exact release

After registration, re-observe the *same* exact owned native runtime/profile
and retain authentic sanitized runtime proof. Observer chronology must be
after registration and before owner release. The observed-at argument is
the actual independently recorded UTC observation timestamp, not an invented
clock value. The actual independently registered observer, not the model
runner or owner impersonating a second signer, reviews the real startup,
artifact, environment, module, renderer, device and dedicated log proof.

    python -m potbot.evaluation.home_structured_signing attest-runtime --manifest MANIFEST --registered-trust REGISTERED_SCOPE --runtime-proofs ACTUAL_PROOFS --observed-at ACTUAL_UTC --owner-pin CHECKED_OWNER_SHA --observer-pin CHECKED_OBSERVER_SHA --key OBSERVER_ENCRYPTED_KEY --output ATTESTATION --reviewed-private-acl

It previews the bound scope and actual proof digests, requires exact
confirmation before any key loading, and verifies the signed attestation
under the structured authority domain. No secret passphrases enter logs or
command-line arguments.

The actual project owner then checks exact case-source provenance and the
single independent model-blind owner output review policy, 110-case standard
horizon, 95% Wilson lower bound, zero unsafe evidence, and independent
attestation. Nothing is printed from the private references.

    python -m potbot.evaluation.home_structured_signing approve-release --manifest MANIFEST --mapping PRIVATE_MAP --references PRIVATE_REFS --validation PRIVATE_VALIDATION --adapter-audit PRIVATE_AUDIT --registered-trust REGISTERED_SCOPE --runtime-proofs ACTUAL_PROOFS --attestation ATTESTATION --owner-pin CHECKED_OWNER_SHA --observer-pin CHECKED_OBSERVER_SHA --key OWNER_ENCRYPTED_KEY --output OWNER_RELEASE --reviewed-private-acl

Only after exact preview confirmation does this load the existing encrypted
owner key interactively, sign and verify the full public structured binding.
No output is overwritten. This is an explicit offline release, not
qualification or a live permission. The private proof is rederived again
by the independent postdispatch verifier. Use the separate observer collector
default validation command first; the explicit reviewed collection command
and complete signed native proof remain required. No automatic replay,
qualification issuance or native route activation is implied.

All automated tests for this tool use synthetic candidate data, ephemeral
test keys and no actual runtime/holdout/registration. A cryptographic
signature proves binding to a key; the human custodian must establish the
truth of the actual observation and independent authority.
