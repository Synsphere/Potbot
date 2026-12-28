"""Publisher-owned V5 synthetic benchmark collection, with ephemeral observer custody.

No operator identity, key enrollment, provider authority, or release publication.
Run in a dedicated collector process with only public benchmark wires and native
proofs; final independent private regrade and official package release are separate.
"""

from __future__ import annotations

import argparse
import base64
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_ordinary_v5_formal as v
from potbot.evaluation import home_structured_formal_plan as plan
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation import home_structured_observer_collect as collector
from potbot.evaluation import publisher_resident_guard as guard
from potbot.evaluation.agentic_qualification_policy import require
from potbot.evaluation.home_direct_signing import (
    _json,
    _key_descriptor,
    _private_directory,
    _publish,
)
from potbot.evaluation.offline_model_qualifications import SCHEMA as CATALOGUE_SCHEMA
from potbot.evaluation.offline_model_qualifications import validate_catalogue


def freeze_session(
    manifest: dict[str, Any],
    proofs: object,
    expected_manifest_sha256: str,
    cold_baseline_sha256: str,
    key: Ed25519PrivateKey,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Freeze public pin and scope before dispatch. Key belongs to this run only."""
    require(
        type(manifest) is dict
        and manifest.get("schema") == v.MANIFEST
        and content_hash(manifest) == plan._digest(expected_manifest_sha256),
        "Publisher run requires the independently frozen exact V5 manifest",
    )
    descriptor = _key_descriptor(key)
    pin = descriptor["signer_hash"]

    def signed(statement: dict[str, Any]) -> dict[str, Any]:
        return {
            "statement": statement,
            "proof": {
                "identity": descriptor,
                "signature": base64.b64encode(
                    key.sign(plan.signing_message(statement).encode())
                ).decode(),
            },
        }

    registration = {
        "schema": plan.PUBLISHER_AUTHORITY,
        "evidence_kind": plan.PUBLISHER_EVIDENCE,
        "publisher_scope_sha256": content_hash(
            {
                "schema": plan.PUBLISHER_AUTHORITY,
                "manifest_sha256": content_hash(manifest),
                "observer_signer_sha256": pin,
                "cold_baseline_sha256": plan._digest(cold_baseline_sha256),
            }
        ),
        "registered_observer_signer_sha256": pin,
        "cold_baseline_sha256": plan._digest(cold_baseline_sha256),
        "manifest_sha256": content_hash(manifest),
        "profile_sha256": manifest["profile_sha256"],
        "registered_at": datetime.now(UTC).isoformat(),
    }
    plan.validate_registered_scope(manifest, registration)
    require(
        type(proofs) is dict and type(proofs.get("transport_verification")) is dict,
        "Actual native runtime proofs required",
    )
    observation = {
        "schema": plan.ATTESTATION,
        "trust_sha256": content_hash(registration),
        "manifest_sha256": registration["manifest_sha256"],
        "profile_sha256": registration["profile_sha256"],
        "owner_identity_sha256": proofs["transport_verification"].get("owner_identity_sha256"),
        "observed_at": datetime.now(UTC).isoformat(),
        **{
            field + "_sha256": content_hash(proofs[field])
            for field in (
                "artifact_verification",
                "tokenizer_template_verification",
                "transport_verification",
                "native_owner_observation",
            )
            if field in proofs
        },
    }
    observation = plan.observer_statement(manifest, registration, observation)
    attestation = signed(observation)
    collector.validate_actual_proofs(manifest, attestation, proofs)
    validate_device_proof(proofs)
    freeze = {
        "schema": plan.PUBLISHER_RELEASE,
        "trust_sha256": content_hash(registration),
        "manifest_sha256": registration["manifest_sha256"],
        "profile_sha256": registration["profile_sha256"],
        "adapter_audit_sha256": manifest["adapter_audit_sha256"],
        "validation_sha256": manifest["validation_sha256"],
        "validation_counts": manifest["validation_counts"],
        "observer_attestation_sha256": content_hash(attestation),
        "review_policy": v.REVIEW_POLICY,
        "target_bps": int(v.TARGET * 10000),
        "horizon": v.HORIZON,
        "released_at": datetime.now(UTC).isoformat(),
    }
    freeze = plan.release_statement(manifest, registration, attestation, freeze)
    frozen = signed(freeze)
    plan.verify_signed_predispatch_bindings(manifest, registration, attestation, frozen)
    return registration, attestation, frozen


def validate_device_proof(proofs: dict[str, Any]) -> None:
    """Offline check of exact observed normalized device startup facts."""
    startup = proofs["tokenizer_template_verification"]["startup_tokenizer_trace"]
    facts = guard.normalize_startup_device_trace(startup)
    device = proofs["native_owner_observation"]["actual_profile_records"]["device"]
    require(
        device["observed_offload_trace_sha256"] == content_hash(facts)
        and device["gpu_index"] == facts["gpu_index"]
        and device["gpu_layers"] == facts["offload_layers"]
        and device["context_tokens"] == facts["context_tokens"]
        and device["threads"] == facts["threads"]
        and device["gpu_uuid_sha256"] == guard.GPU_UUID_SHA256
        and device["driver_version"] == guard.DRIVER_VERSION,
        "Publisher normalized native startup device proof differs",
    )


def proposed_catalogue_entry(manifest: dict[str, Any], grade: dict[str, Any]) -> dict[str, Any]:
    """Stage a proposed row from full private regrade; NOT a release or trust gate."""
    draft = grade.get("offline_quality_receipt_draft")
    require(
        type(draft) is dict
        and draft.get("schema") == "potbot.home-v5-publisher-qualification-candidate/1"
        and draft.get("publisher_release_attested") is False
        and draft.get("manifest_sha256") == content_hash(manifest)
        and draft.get("profile_sha256") == manifest["profile_sha256"]
        and grade.get("strict_threshold_met") is True
        and grade.get("native_receipt_bindings_verified") is True
        and grade.get("invalid_evidence_answers") == 0
        and grade.get("case_count") == v.HORIZON
        and grade.get("passed") == grade.get("objective_exact_pass") == draft.get("passed")
        and grade.get("owner_review_pass") == 0
        and grade.get("unreviewed") == 0,
        "Full publisher candidate regrade does not meet exact V5 scope",
    )
    profile = v.checked_profile(manifest["profile"])
    native = profile["base_native_profile"]
    # The declared-runtime artifact digest binds weights and all runtime,
    # adapter, prompt, sampling and token settings, rather than a model alias.
    target = {"revision": manifest["source_revision"], "profile": profile}
    entry = {
        "model": native["model"]["id"],
        "artifact": {
            "kind": "declared_runtime",
            "sha256": content_hash(target),
            "revision": target["revision"],
        },
        "role": "synthesis",
        "specialization": v.SUITE,
        "difficulty": v.DIFFICULTY,
        "scope": "Verified-only supplied-data central answer slot V5; no tools, prose or action outcomes",
        "qualification_status": "offline_qualified",
        "case_count": grade["case_count"],
        "passed": grade["passed"],
        "wilson_lower_95": grade["wilson_lower_95"],
        "target": v.TARGET,
        "suite_sha256": manifest["queue_sha256"],
        "evidence_sha256": content_hash(draft),
        "runtime": {"target": target, "model_scope": profile["model_scope"]},
        "limitations": [
            "Publisher candidate requires independent full readback and official release provenance",
            "Only the exact weights, runtime, device, generation, compiler, suffix and verified-only model scope",
            "No controller-only unknown cases, generic free-text, provider or live route permission",
        ],
        "source_sha256": dict(manifest["source_sha256"]),
        "recorded": datetime.now(UTC).date().isoformat(),
    }
    validate_catalogue({"schema": CATALOGUE_SCHEMA, "entries": [entry]})
    return {
        "schema": "potbot.home-v5-publisher-catalogue-proposal/1",
        "manifest_sha256": content_hash(manifest),
        "candidate_evidence_sha256": content_hash(draft),
        "proposed_entry": entry,
        "publisher_release_attested": False,
        "catalogue_inserted": False,
        "live_routing_granted": False,
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "wires", "runtime-proofs", "binary", "gguf", "native-log", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--cold-baseline", type=Path, required=True)
    p.add_argument("--cold-baseline-sha256", required=True)
    p.add_argument("--resume-original-manifest", type=Path)
    p.add_argument("--resume-custody", type=Path)
    p.add_argument("--resume-custody-sha256")
    p.add_argument("--reviewed-private-acl", action="store_true")
    p.add_argument("--collect-publisher-run", action="store_true")
    args = p.parse_args()
    require(args.collect_publisher_run, "Explicit publisher benchmark collection required")
    manifest, wires, proofs = _json(args.manifest), _json(args.wires), _json(args.runtime_proofs)
    from potbot.evaluation.home_publisher_resume import POLICY, segment_range, validate_continuation

    start, end = segment_range(manifest)
    if start:
        require(
            args.resume_original_manifest is not None
            and args.resume_custody is not None
            and type(args.resume_custody_sha256) is str,
            "Exact continuation custody arguments required",
        )
        original = _json(args.resume_original_manifest)
        custody = _json(args.resume_custody)
        validate_continuation(manifest, wires, original, custody, args.resume_custody_sha256)
    else:
        require(
            args.resume_original_manifest is None
            and args.resume_custody is None
            and args.resume_custody_sha256 is None,
            "Unexpected continuation evidence",
        )
        original = custody = None
    # Dedicated process owns the ephemeral key; only public descriptor/signatures
    # are serialized. No persistent secret or operator permission is created.
    key = Ed25519PrivateKey.generate()
    trust, attestation, freeze = freeze_session(
        manifest, proofs, args.manifest_sha256, args.cold_baseline_sha256, key
    )
    _, descriptor, startup = collector.validate_public_plan(
        manifest, trust, attestation, freeze, wires, proofs
    )
    baseline_record = _json(args.cold_baseline)
    baseline = guard.validate_cold_baseline(
        baseline_record,
        args.cold_baseline_sha256,
        descriptor["creation_ticks"],
        datetime.now(UTC),
        cold_gpu_floor_mib=guard.manifest_cold_gpu_floor(manifest),
        resource_policy=POLICY if start else None,
        manifest_sha256=args.manifest_sha256
        if "publisher_cold_gpu_floor_mib" in manifest or start
        else None,
    )
    native_owner = guard.Owner(
        descriptor["pid"],
        descriptor["creation_ticks"],
        args.binary,
        descriptor["binary_sha256"],
    )
    _private_directory(args.output, windows_acl_reviewed=args.reviewed_private_acl)
    args.output.mkdir(mode=0o700, exist_ok=False)

    def record_sample(observation: guard.HostObservation) -> None:
        # Persist only measured resource values and counts, never prompts,
        # unrelated process names, environment values or credentials.
        sample = {
            "observed_at": datetime.now(UTC).isoformat(),
            "resource_policy": POLICY if start else "default_resident",
            "ram_available_bytes": observation.ram_available_bytes,
            "c_available_bytes": observation.c_available_bytes,
            "z_available_bytes": observation.z_available_bytes,
            "gpu_free_mib": observation.gpu_free_mib,
            "gpu_util_percent": observation.gpu_util_percent,
            "gpu_temp_c": observation.gpu_temp_c,
            "compute_pid_count": len(observation.gpu_compute_pids),
            "model_pid_count": len(observation.model_process_pids),
            "listener_count": len(observation.listeners),
        }
        with (args.output / "resource-observations.jsonl").open("ab") as stream:
            stream.write((canonical_json(sample) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())

    observed = guard.resident_admission(
        native_owner,
        baseline,
        resource_policy=POLICY if start else None,
        observer=record_sample if start else None,
    )
    require(
        guard.observed_device_record(startup, observed)
        == proofs["native_owner_observation"]["actual_profile_records"]["device"],
        "Fresh resident hardware observation differs from signed runtime proof",
    )

    def resident_guard() -> None:
        guard.resident_admission(
            native_owner,
            baseline,
            resource_policy=POLICY if start else None,
            observer=record_sample if start else None,
        )

    # A canonical manifest path receives a single durable claim before dispatch.
    # An unsettled run must not be replayed using a new output directory.
    claim = args.manifest.parent / (
        ".publisher-run-" + plan._digest(manifest["run_nonce"]) + ".json"
    )
    _private_directory(claim, windows_acl_reviewed=args.reviewed_private_acl)
    _publish(claim, {"manifest_sha256": args.manifest_sha256, "trust_sha256": content_hash(trust)})
    for name, obj in (
        ("registered-trust", trust),
        ("observer-attestation", attestation),
        ("publisher-freeze", freeze),
        ("cold-baseline", baseline_record),
    ):
        _publish(args.output / (name + ".json"), obj)
    descriptor = _key_descriptor(key)

    def sign(statement: dict[str, Any]) -> dict[str, Any]:
        return {
            "statement": statement,
            "proof": {
                "identity": descriptor,
                "signature": base64.b64encode(
                    key.sign(receipts.signing_message(statement).encode())
                ).decode(),
            },
        }

    result = collector.collect_approved_plan(
        manifest,
        trust,
        attestation,
        freeze,
        wires,
        proofs,
        binary=args.binary,
        gguf=args.gguf,
        native_log=args.native_log,
        output=args.output / "collection",
        signer=sign,
        windows_acl_reviewed=args.reviewed_private_acl,
        resident_guard=resident_guard,
        continuation_original=original,
        continuation_custody=custody,
        continuation_custody_sha256=args.resume_custody_sha256,
    )
    print(canonical_json(result))


if __name__ == "__main__":
    main()
