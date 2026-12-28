"""Explicit local structured Home authority tools; no launch or inference.

Independent custody registers the exact reviewed scope. An encrypted observer
key and separate owner key are used only after terminal confirmation. This is
not a key generation, system enrollment, execution or qualification command.
"""

from __future__ import annotations

import argparse
import base64
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_structured_formal_plan as plan
from potbot.evaluation import home_structured_observer_collect as collect
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_direct_signing import (
    _check_public,
    _confirm,
    _json,
    _key_descriptor,
    _load_key,
    _private_directory,
    _publish,
)

REAL_EVIDENCE = "operator_observed_structured_runtime"


def registered_scope(
    manifest: dict[str, Any],
    *,
    owner_public: object,
    observer_public: object,
    owner_pin: str,
    observer_pin: str,
    registered_at: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Construct exact reviewed registration record, not a system enrollment."""
    _check_public(owner_public, owner_pin)
    _check_public(observer_public, observer_pin)
    trust = {
        "schema": plan.AUTHORITY,
        "evidence_kind": REAL_EVIDENCE,
        "registered_owner_signer_sha256": owner_pin,
        "registered_observer_signer_sha256": observer_pin,
        "manifest_sha256": content_hash(manifest),
        "profile_sha256": manifest["profile_sha256"],
        "registered_at": registered_at,
    }
    plan.validate_registered_scope(manifest, trust, now=now)
    return trust


def checked_trust(
    manifest: dict[str, Any],
    trust: object,
    owner_pin: str,
    observer_pin: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    t, _, _ = plan.validate_registered_scope(manifest, trust, now=now)
    require(
        t["evidence_kind"] == REAL_EVIDENCE
        and t["registered_owner_signer_sha256"] == plan._digest(owner_pin)
        and t["registered_observer_signer_sha256"] == plan._digest(observer_pin),
        "Independent registered signer pins or observed evidence differ",
    )
    return t


def observation_statement(
    manifest: dict[str, Any],
    trust: dict[str, Any],
    proofs: object,
    observed_at: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    require(trust["evidence_kind"] == REAL_EVIDENCE, "Actual observed evidence required")
    records = fields(
        proofs,
        {
            "schema",
            "artifact_verification",
            "tokenizer_template_verification",
            "transport_verification",
            "native_owner_observation",
        },
        "actual runtime proof records",
    )
    transport = records["transport_verification"]
    require(type(transport) is dict, "Actual transport proof required")
    statement = {
        "schema": plan.ATTESTATION,
        "trust_sha256": content_hash(trust),
        "manifest_sha256": trust["manifest_sha256"],
        "profile_sha256": trust["profile_sha256"],
        "owner_identity_sha256": transport.get("owner_identity_sha256"),
        "observed_at": observed_at,
        **{k + "_sha256": content_hash(v) for k, v in records.items() if k != "schema"},
    }
    statement = plan.observer_statement(manifest, trust, statement, now=now)
    collect.validate_actual_proofs(manifest, {"statement": statement, "proof": {}}, records)
    return statement


def owner_release_statement(
    manifest: dict[str, Any],
    trust: dict[str, Any],
    observer: object,
    proofs: object,
    released_at: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    require(trust["evidence_kind"] == REAL_EVIDENCE, "Actual observed evidence required")
    collect.validate_actual_proofs(manifest, observer, proofs)
    statement = {
        "schema": plan.RELEASE,
        "trust_sha256": content_hash(trust),
        "manifest_sha256": trust["manifest_sha256"],
        "profile_sha256": trust["profile_sha256"],
        "adapter_audit_sha256": manifest["adapter_audit_sha256"],
        "validation_sha256": manifest["validation_sha256"],
        "validation_counts": manifest["validation_counts"],
        "observer_attestation_sha256": content_hash(observer),
        "review_policy": plan.review_policy_for_manifest(manifest),
        "target_bps": int(plan.TARGET * 10000),
        "horizon": plan.HORIZON,
        "released_at": released_at,
    }
    return plan.release_statement(manifest, trust, observer, statement, now=now)


def sign_reviewed(key: Ed25519PrivateKey, statement: dict[str, Any], pin: str) -> dict[str, Any]:
    descriptor = _key_descriptor(key)
    require(descriptor["signer_hash"] == pin, "Local encrypted key differs from registered signer")
    proof = {
        "identity": descriptor,
        "signature": base64.b64encode(key.sign(plan.signing_message(statement).encode())).decode(),
    }
    envelope = {"statement": statement, "proof": proof}
    plan._signed(envelope, pin, statement)
    return envelope


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("register-reviewed-scope", "attest-runtime", "approve-release"):
        p = commands.add_parser(cmd)
        p.add_argument("--manifest", type=Path, required=True)
        p.add_argument("--owner-pin", required=True)
        p.add_argument("--observer-pin", required=True)
        p.add_argument("--output", type=Path, required=True)
        p.add_argument("--runtime-proofs", type=Path, required=True)
        p.add_argument("--reviewed-private-acl", action="store_true")
        if cmd in ("register-reviewed-scope", "approve-release"):
            for arg in ("mapping", "references", "validation", "adapter-audit"):
                p.add_argument("--" + arg, type=Path, required=True)
        if cmd == "register-reviewed-scope":
            p.add_argument("--owner-public", type=Path, required=True)
            p.add_argument("--observer-public", type=Path, required=True)
        else:
            p.add_argument("--registered-trust", type=Path, required=True)
            p.add_argument("--key", type=Path, required=True)
            if cmd == "attest-runtime":
                p.add_argument("--observed-at", required=True)
            else:
                p.add_argument("--attestation", type=Path, required=True)
    return parser


def run(args: argparse.Namespace) -> None:
    # Private artifacts remain in independently reviewed, non-repository custody.
    _private_directory(args.output, windows_acl_reviewed=args.reviewed_private_acl)
    require(not args.output.exists(), "Output already exists")
    m = _json(args.manifest)
    now = datetime.now(UTC)
    if args.command != "attest-runtime":
        plan.verify_private_manifest(
            m,
            mapping_rows=_json(args.mapping),
            sealed_references=_json(args.references),
            validation_records=_json(args.validation),
            adapter_audit=_json(args.adapter_audit),
        )
    if args.command == "register-reviewed-scope":
        trust = registered_scope(
            m,
            owner_public=_json(args.owner_public),
            observer_public=_json(args.observer_public),
            owner_pin=args.owner_pin,
            observer_pin=args.observer_pin,
            registered_at=now.isoformat(),
            now=now,
        )
        # Initial capture checks actual proof content before registration. Re-observe
        # separately after registration for the signed attestation chronology.
        initial = observation_statement(
            m, trust, _json(args.runtime_proofs), now.isoformat(), now=now
        )
        print(
            canonical_json(
                {
                    "initial_proof_statement": initial,
                    "registration": trust,
                    "profile": m["profile"],
                    "validation_counts": m["validation_counts"],
                    "horizon": m["horizon"],
                    "target_bps": m["target_bps"],
                    "system_enrollment": False,
                }
            )
        )
        _confirm("REGISTER IN INDEPENDENT CUSTODY", content_hash(trust))
        _publish(args.output, trust)
        return
    t = checked_trust(m, _json(args.registered_trust), args.owner_pin, args.observer_pin, now=now)
    proofs = _json(args.runtime_proofs)
    if args.command == "attest-runtime":
        statement = observation_statement(m, t, proofs, args.observed_at, now=now)
        pin = args.observer_pin
        phrase = "ATTEST ACTUAL INDEPENDENT OBSERVATION"
    else:
        observer = _json(args.attestation)
        statement = owner_release_statement(m, t, observer, proofs, now.isoformat(), now=now)
        pin = args.owner_pin
        phrase = "APPROVE STRUCTURED OFFLINE RELEASE"
    # Only redacted public scope / proof hashes, no sealed private references.
    print(
        canonical_json(
            {
                "statement": statement,
                "profile": m["profile"],
                "registered_owner_pin": args.owner_pin,
                "registered_observer_pin": args.observer_pin,
                "validation_counts": m["validation_counts"],
                "horizon": m["horizon"],
                "target_bps": m["target_bps"],
                "review_policy": plan.review_policy_for_manifest(m),
                "quality_verified": False,
                "live_routing_granted": False,
            }
        )
    )
    _confirm(phrase, content_hash(statement))
    key = _load_key(args.key, windows_acl_reviewed=args.reviewed_private_acl)
    envelope = sign_reviewed(key, statement, pin)
    if args.command == "approve-release":
        plan.verify_signed_predispatch_bindings(m, t, observer, envelope)
    _publish(args.output, envelope)


def main() -> None:
    run(_parser().parse_args())


if __name__ == "__main__":
    main()
