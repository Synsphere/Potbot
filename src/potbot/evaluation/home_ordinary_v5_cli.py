"""Explicit local unsigned V5 plan preparation and complete native receipt verification."""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_ordinary_v5_formal as v
from potbot.evaluation import home_structured_formal_plan as plan
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation.agentic_qualification_policy import require
from potbot.evaluation.home_direct_qualification import _strict_json
from potbot.evaluation.home_direct_signing import (
    _canonical_file,
    _json,
    _private_directory,
    _publish,
    _read_bytes,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "verify"):
        sub = commands.add_parser(command)
        for name in ("mapping", "references", "validation", "adapter-audit", "output"):
            sub.add_argument("--" + name, type=Path, required=True)
        sub.add_argument("--reviewed-private-acl", action="store_true")
        if command == "prepare":
            sub.add_argument("--profile", type=Path, required=True)
            sub.add_argument("--publisher-cold-gpu-floor-mib", type=int, choices=[4500])
            sub.add_argument("--resume-original-manifest", type=Path)
            sub.add_argument("--resume-original-wires", type=Path)
            sub.add_argument("--resume-custody", type=Path)
            sub.add_argument("--resume-custody-sha256")
            sub.add_argument("--source-revision", required=True)
            sub.add_argument("--queue-sha256", required=True)
            sub.add_argument("--sealed-key-sha256", required=True)
            sub.add_argument("--wires-output", type=Path, required=True)
        else:
            sub.add_argument("--publisher-manifest-sha256")
            sub.add_argument("--publisher-cold-baseline", type=Path)
            sub.add_argument("--resume-original-manifest", type=Path)
            sub.add_argument("--resume-custody", type=Path)
            sub.add_argument("--resume-custody-sha256")
            for name in (
                "manifest",
                "registered-trust",
                "observer-attestation",
                "owner-release",
                "runtime-proofs",
                "collector-directory",
            ):
                sub.add_argument("--" + name, type=Path, required=True)
    return parser


def run(args: argparse.Namespace) -> None:
    """Explicit local unsigned preparation or complete receipt verification."""
    _private_directory(args.output, windows_acl_reviewed=args.reviewed_private_acl)
    require(not args.output.exists(), "Output already exists")
    mapping, refs = _json(args.mapping), _json(args.references)
    validations, audit = _json(args.validation), _json(args.adapter_audit)
    require(
        all(type(rows) is list for rows in (mapping, refs, validations)),
        "Explicit private case/reference/validation row arrays required",
    )
    if args.command == "prepare":
        _private_directory(args.wires_output, windows_acl_reviewed=args.reviewed_private_acl)
        require(
            not args.wires_output.exists() and args.wires_output != args.output,
            "Separate new public wire file required",
        )
        segment = None
        resume_args = (
            args.resume_original_manifest,
            args.resume_original_wires,
            args.resume_custody,
            args.resume_custody_sha256,
        )
        if any(a is not None for a in resume_args):
            require(
                all(a is not None for a in resume_args)
                and args.publisher_cold_gpu_floor_mib is None,
                "Complete continuation custody and original public wire set required",
            )
            from potbot.evaluation.home_publisher_resume import make_segment

            segment = make_segment(
                _json(args.resume_original_manifest),
                _json(args.resume_original_wires),
                _json(args.resume_custody),
                args.resume_custody_sha256,
            )
        manifest, wires = plan.prepare_manifest(
            v.checked_profile(_json(args.profile)),
            mapping,
            refs,
            validations,
            source_revision=args.source_revision,
            run_nonce=secrets.token_hex(32),
            queue_sha256=args.queue_sha256,
            sealed_key_sha256=args.sealed_key_sha256,
            adapter_audit=audit,
            publisher_cold_gpu_floor_mib=args.publisher_cold_gpu_floor_mib,
            publisher_segment=segment,
        )
        if segment is not None:
            from potbot.evaluation.home_publisher_resume import validate_continuation

            validate_continuation(
                manifest,
                list(wires),
                _json(args.resume_original_manifest),
                _json(args.resume_custody),
                args.resume_custody_sha256,
            )
        _publish(args.output, manifest)
        _publish(args.wires_output, list(wires))
        print(
            canonical_json(
                {
                    "manifest_sha256": content_hash(manifest),
                    "profile_sha256": manifest["profile_sha256"],
                    "suite": v.SUITE,
                    "horizon": v.HORIZON,
                    "source_kind_counts": manifest["source_kind_counts"],
                    "formal_release_granted": False,
                }
            )
        )
        return
    manifest = _json(args.manifest)
    require(
        type(manifest) is dict and manifest.get("schema") == v.MANIFEST,
        "Verify requires exact V5 manifest",
    )
    from potbot.evaluation.home_publisher_resume import POLICY, segment_range

    start, end = segment_range(manifest)
    trust = _json(args.registered_trust)
    if plan.is_publisher_run(trust):
        from potbot.evaluation.home_direct_qualification import _utc
        from potbot.evaluation.publisher_resident_guard import (
            manifest_cold_gpu_floor,
            validate_cold_baseline,
        )

        require(
            args.publisher_cold_baseline is not None,
            "Publisher regrade needs original cold baseline",
        )
        validate_cold_baseline(
            _json(args.publisher_cold_baseline),
            trust["cold_baseline_sha256"],
            _json(args.runtime_proofs)["native_owner_observation"]["descriptor"]["creation_ticks"],
            _utc(trust["registered_at"]),
            cold_gpu_floor_mib=manifest_cold_gpu_floor(manifest),
            resource_policy=POLICY if start else None,
            manifest_sha256=content_hash(manifest)
            if "publisher_cold_gpu_floor_mib" in manifest or start
            else None,
        )
        require(
            content_hash(manifest) == plan._digest(args.publisher_manifest_sha256),
            "Publisher regrade needs independently retained exact manifest commitment",
        )
    else:
        require(
            args.publisher_manifest_sha256 is None and args.publisher_cold_baseline is None,
            "Publisher commitment requires publisher custody",
        )
    directory = args.collector_directory
    require(
        directory.is_absolute()
        and directory.resolve(strict=True) == directory
        and directory.is_dir(),
        "Canonical collector directory required",
    )
    observations = [_json(directory / f"attempt-{i:03}.json") for i in range(start, end)]
    journal = _read_bytes(_canonical_file(directory / "journal.jsonl"), 4 * 1024 * 1024).decode(
        "utf-8"
    )
    events = [_strict_json(line) for line in journal.splitlines()]
    require(len(events) == 2 * (end - start), "Incomplete or extra native journal events")
    final = receipts.verify_structured_native_run(
        manifest,
        trust,
        _json(args.observer_attestation),
        _json(args.owner_release),
        observations,
        mapping_rows=mapping,
        sealed_references=refs,
        validation_records=validations,
        adapter_audit=audit,
        owner_reviews={},
        journal_events=events,
        run_end_envelope=_json(directory / "run-end.json"),
        runtime_proofs=_json(args.runtime_proofs),
        continuation_original=_json(args.resume_original_manifest) if start else None,
        continuation_custody=_json(args.resume_custody) if start else None,
        continuation_custody_sha256=args.resume_custody_sha256 if start else None,
    )
    if not start and plan.is_publisher_run(trust) and final["strict_threshold_met"]:
        from potbot.evaluation.home_ordinary_v5_publisher import proposed_catalogue_entry

        final["publisher_catalogue_proposal"] = proposed_catalogue_entry(manifest, final)
    _publish(args.output, final)
    print(
        canonical_json(
            {
                "suite": final["suite"],
                "passed": final["passed"],
                "case_count": final["case_count"],
                "strict_threshold_met": final["strict_threshold_met"],
                "offline_quality_verified": False,
                "live_routing_granted": False,
            }
        )
    )


def main() -> None:
    run(_parser().parse_args())


if __name__ == "__main__":
    main()
