"""Interactive offline signing helper for the direct Home quality gate.

Run locally under each distinct signer's custody. The CLI never enrolls a
signer, starts inference, reads an existing native vault, or imports keys
from a benchmark package. Only public descriptors and signed evidence leave
the signer's private directory. A signer must review actual proof records.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_direct_qualification import (
    MANIFEST,
    OFFLINE_RELEASE,
    OWNER_ATTESTATION,
    TRUST,
    _digest,
    _signed,
    _utc,
    direct_manifest,
    signing_message,
    verify_offline_direct_home_quality,
)
from potbot.evaluation.home_free_text_bench import HORIZONS, TARGETS
from potbot.security.public import public_identity_descriptor, verify_public_identity

DRAFT = "potbot.home-direct-offline-draft/1"
APPROVED = "potbot.home-direct-offline-approved-plan/1"
MAX_PUBLIC_BYTES = 4 * 1024 * 1024
MAX_RUN_BYTES = 64 * 1024 * 1024
PROOF_NAMES = (
    "native_owner_observation_sha256",
    "artifact_verification_sha256",
    "tokenizer_template_verification_sha256",
    "transport_verification_sha256",
)


def _canonical_file(path: Path) -> Path:
    require(
        path.is_absolute()
        and not path.is_symlink()
        and path.resolve(strict=True) == path
        and path.is_file(),
        "Expected a canonical regular file",
    )
    return path


def _read_bytes(path: Path, maximum: int) -> bytes:
    file = _canonical_file(path)
    with file.open("rb") as source:
        before = os.fstat(source.fileno())
        require(stat.S_ISREG(before.st_mode), "Expected regular file")
        raw = source.read(maximum + 1)
        after = os.fstat(source.fileno())
    require(
        len(raw) <= maximum
        and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
        "File exceeded bound or changed",
    )
    return raw


def _json(path: Path, maximum: int = MAX_PUBLIC_BYTES) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        value = {}
        for key, item in items:
            require(key not in value, "Duplicate JSON field")
            value[key] = item
        return value

    def nonfinite(_: str) -> None:
        raise InvalidInputError("Invalid nonfinite JSON")

    return json.loads(_read_bytes(path, maximum), object_pairs_hook=pairs, parse_constant=nonfinite)


def _new_file(path: Path, data: bytes) -> None:
    require(
        path.is_absolute()
        and path.parent.resolve(strict=True) == path.parent
        and path.parent.is_dir(),
        "Output parent must be canonical/existing",
    )
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
    )
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _publish(path: Path, document: object) -> None:
    # No replacement of existing public artifacts or vault paths.
    _new_file(path, (canonical_json(document) + "\n").encode())


def _private_directory(path: Path, *, windows_acl_reviewed: bool) -> None:
    parent = path.parent
    require(
        path.is_absolute() and parent.resolve(strict=True) == parent and parent.is_dir(),
        "Private key needs a canonical existing private directory",
    )
    if os.name == "nt":
        require(
            parent.is_relative_to(Path.home().resolve()) and windows_acl_reviewed,
            "Windows requires a user-profile private directory with reviewed owner-only ACL",
        )
        require(
            not any(
                part.lower() in (".git", "github", "onedrive", "dropbox") for part in parent.parts
            ),
            "Do not place key in a repository or shared storage",
        )
    else:
        info = parent.stat()
        require(
            info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
            "Private directory must belong to signer and deny group/other access",
        )


def _key_descriptor(key: Ed25519PrivateKey) -> dict[str, Any]:
    return public_identity_descriptor(key.public_key().public_bytes_raw())


def _load_key(path: Path, *, windows_acl_reviewed: bool) -> Ed25519PrivateKey:
    _private_directory(path, windows_acl_reviewed=windows_acl_reviewed)
    path = _canonical_file(path)
    if os.name != "nt":
        info = path.stat()
        require(
            info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
            "Private key file must be owner-only",
        )
    raw = _read_bytes(path, 65536)
    require(
        raw.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"),
        "Only encrypted dedicated PKCS8 private key files are accepted",
    )
    require(os.isatty(0), "Passphrase input requires an interactive local terminal")
    password = getpass.getpass("Local key passphrase (never shared): ").encode()
    key = serialization.load_pem_private_key(raw, password=password)
    require(isinstance(key, Ed25519PrivateKey), "Expected Ed25519 private key")
    return key


def _sign(key: Ed25519PrivateKey, statement: dict[str, Any], pin: str) -> dict[str, Any]:
    descriptor = _key_descriptor(key)
    require(
        descriptor["signer_hash"] == pin,
        "Local private key differs from independently pinned signer",
    )
    proof = {
        "identity": descriptor,
        "signature": base64.b64encode(key.sign(signing_message(statement).encode())).decode(),
    }
    return {"statement": statement, "proof": proof}


def _check_public(document: object, pin: str) -> dict[str, Any]:
    identity = verify_public_identity(document, expected_signer_hash=_digest(pin))
    return public_identity_descriptor(identity.public_key)


def prepare_plan(
    profile: object,
    *,
    source_revision: str,
    level: str,
    run_nonce: str,
    operator_public: object,
    operator_pin: str,
    observer_public: object,
    observer_pin: str,
) -> dict[str, Any]:
    operator = _check_public(operator_public, operator_pin)
    observer = _check_public(observer_public, observer_pin)
    require(operator_pin != observer_pin, "Operator and independent observer keys must differ")
    manifest = direct_manifest(
        profile, source_revision=source_revision, split="holdout", level=level, run_nonce=run_nonce
    )
    return {
        "schema": DRAFT,
        "manifest": manifest,
        "manifest_sha256": content_hash(manifest),
        "operator_public": operator,
        "observer_public": observer,
        "authority_granted": False,
    }


def _checked_manifest(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidInputError("Expected frozen manifest")
    expected = direct_manifest(
        raw["profile"],
        source_revision=raw["source_revision"],
        split="holdout",
        level=raw["level"],
        run_nonce=raw["run_nonce"],
    )
    require(
        canonical_json(raw) == canonical_json(expected) and raw.get("schema") == MANIFEST,
        "Manifest differs from current frozen strict Home compiler and source",
    )
    return expected


def _check_draft(raw: object, operator_pin: str, observer_pin: str) -> dict[str, Any]:
    draft = fields(
        raw,
        {
            "schema",
            "manifest",
            "manifest_sha256",
            "operator_public",
            "observer_public",
            "authority_granted",
        },
        "unsigned plan draft",
    )
    require(
        draft["schema"] == DRAFT and draft["authority_granted"] is False,
        "Expected unsigned, non-authorizing draft",
    )
    manifest = _checked_manifest(draft["manifest"])
    require(draft["manifest_sha256"] == content_hash(manifest), "Draft digest mismatch")
    _check_public(draft["operator_public"], operator_pin)
    _check_public(draft["observer_public"], observer_pin)
    require(operator_pin != observer_pin, "Operator and observer identities must differ")
    return draft


def approve_plan(
    raw: object, *, operator_pin: str, observer_pin: str, key: Ed25519PrivateKey, approved_at: str
) -> dict[str, Any]:
    """Operator signs exact frozen holdout, but not yet an execution release."""
    draft = _check_draft(raw, operator_pin, observer_pin)
    _utc(approved_at)
    manifest = draft["manifest"]
    trust = {
        "schema": TRUST,
        "evidence_kind": "operator_observed_direct_runtime",
        "manifest_sha256": draft["manifest_sha256"],
        "profile_sha256": manifest["profile_sha256"],
        "manifest_signer_sha256": operator_pin,
        "observer_signer_sha256": observer_pin,
        "approved_at": approved_at,
    }
    return {
        "schema": APPROVED,
        "trust": trust,
        "manifest": _sign(key, manifest, operator_pin),
        "offline_release_granted": False,
    }


def _check_approved(
    raw: object, operator_pin: str, observer_pin: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    value = fields(raw, {"schema", "trust", "manifest", "offline_release_granted"}, "approved plan")
    require(
        value["schema"] == APPROVED and value["offline_release_granted"] is False,
        "Expected plan approval, not an offline release",
    )
    trust = fields(
        value["trust"],
        {
            "schema",
            "evidence_kind",
            "manifest_sha256",
            "profile_sha256",
            "manifest_signer_sha256",
            "observer_signer_sha256",
            "approved_at",
        },
        "plan trust",
    )
    envelope = fields(value["manifest"], {"statement", "proof"}, "signed manifest")
    manifest = _checked_manifest(envelope["statement"])
    require(
        trust["schema"] == TRUST
        and trust["evidence_kind"] == "operator_observed_direct_runtime"
        and trust["manifest_sha256"] == content_hash(manifest)
        and trust["profile_sha256"] == manifest["profile_sha256"]
        and operator_pin != observer_pin
        and trust["manifest_signer_sha256"] == operator_pin
        and trust["observer_signer_sha256"] == observer_pin,
        "Plan trust does not match independent pins",
    )
    _utc(trust["approved_at"])
    _signed(envelope, operator_pin, manifest)
    return trust, manifest


def _proof_hashes(paths: dict[str, Path]) -> dict[str, str]:
    require(
        set(paths) == set(PROOF_NAMES), "All four independent native proof records are required"
    )
    require(len(set(paths.values())) == 4, "Native proof records must be distinct files")
    hashes = {
        name: hashlib.sha256(_read_bytes(paths[name], MAX_PUBLIC_BYTES)).hexdigest()
        for name in PROOF_NAMES
    }
    require(len(set(hashes.values())) == 4, "Native proof content must be distinct")
    return hashes


def owner_statement(
    approved: object,
    *,
    operator_pin: str,
    observer_pin: str,
    owner_identity: str,
    proof_hashes: dict[str, str],
    observed_at: str,
) -> dict[str, Any]:
    trust, manifest = _check_approved(approved, operator_pin, observer_pin)
    require(
        _utc(trust["approved_at"]) <= _utc(observed_at), "Owner observation predates plan approval"
    )
    require(set(proof_hashes) == set(PROOF_NAMES), "Missing actual owner proof record")
    profile = manifest["profile"]
    return {
        "schema": OWNER_ATTESTATION,
        "manifest_sha256": trust["manifest_sha256"],
        "profile_sha256": trust["profile_sha256"],
        "owner_identity_sha256": _digest(owner_identity),
        "observed_gguf_sha256": profile["model"]["gguf_sha256"],
        "observed_runtime_sha256": content_hash(profile["runtime"]),
        "observed_tokenizer_sha256": profile["model"]["tokenizer_sha256"],
        "observed_template_sha256": profile["model"]["chat_template_sha256"],
        **{key: _digest(value) for key, value in proof_hashes.items()},
        "observed_at": observed_at,
    }


def release_statement(
    approved: object,
    attestation: object,
    *,
    operator_pin: str,
    observer_pin: str,
    proof_hashes: dict[str, str],
    released_at: str,
) -> dict[str, Any]:
    trust, manifest = _check_approved(approved, operator_pin, observer_pin)
    att = fields(attestation, {"statement", "proof"}, "owner attestation")
    row = fields(
        att["statement"],
        {
            "schema",
            "manifest_sha256",
            "profile_sha256",
            "owner_identity_sha256",
            "observed_gguf_sha256",
            "observed_runtime_sha256",
            "observed_tokenizer_sha256",
            "observed_template_sha256",
            *PROOF_NAMES,
            "observed_at",
        },
        "owner statement",
    )
    expected = owner_statement(
        approved,
        operator_pin=operator_pin,
        observer_pin=observer_pin,
        owner_identity=row["owner_identity_sha256"],
        proof_hashes=proof_hashes,
        observed_at=row["observed_at"],
    )
    _signed(attestation, observer_pin, expected)
    require(
        _utc(row["observed_at"]) <= _utc(released_at), "Offline release predates owner observation"
    )
    level = manifest["level"]
    return {
        "schema": OFFLINE_RELEASE,
        "scope": "offline_home_quality_only",
        "trust_sha256": content_hash(trust),
        "manifest_sha256": trust["manifest_sha256"],
        "profile_sha256": trust["profile_sha256"],
        "owner_attestation_sha256": content_hash(attestation),
        "grader_sha256": manifest["grader_sha256"],
        "specialization": "free_text_synthesis",
        "difficulty": level,
        "case_count": HORIZONS[level],
        "target_bps": int(TARGETS[level] * 10000),
        "released_at": released_at,
    }


def _confirm(what: str, digest: str) -> None:
    # Only local interactive operator/observer review; no noninteractive flag.
    require(
        os.isatty(0) and os.isatty(1), "Signing approval requires an interactive local terminal"
    )
    expected = what + " " + digest
    require(
        input("After reviewing the exact public scope, type " + expected + " to continue: ")
        == expected,
        "Exact approval not supplied",
    )


def _pins(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--operator-pin", required=True)
    parser.add_argument("--observer-pin", required=True)


def _key_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--windows-directory-acl-reviewed", action="store_true")


def _proof_args(parser: argparse.ArgumentParser) -> None:
    for name in PROOF_NAMES:
        parser.add_argument(
            "--" + name.removesuffix("_sha256").replace("_", "-"),
            dest=name,
            type=Path,
            required=True,
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser(
        "create-key", help="explicitly create a dedicated encrypted local key; no enrollment"
    )
    _key_arg(create)
    create.add_argument("--role", choices=("operator", "observer"), required=True)
    create.add_argument("--public-output", type=Path, required=True)
    public = sub.add_parser("publish", help="publish only existing encrypted key public identity")
    _key_arg(public)
    public.add_argument("--public-output", type=Path, required=True)
    plan = sub.add_parser("prepare-plan", help="freeze unsigned exact Home holdout")
    _pins(plan)
    plan.add_argument("--operator-public", type=Path, required=True)
    plan.add_argument("--observer-public", type=Path, required=True)
    plan.add_argument("--profile", type=Path, required=True)
    plan.add_argument("--revision", required=True)
    plan.add_argument("--level", choices=sorted(HORIZONS), required=True)
    plan.add_argument("--output", type=Path, required=True)
    approve = sub.add_parser(
        "approve-plan", help="operator signs frozen scope, not execution release"
    )
    _pins(approve)
    _key_arg(approve)
    approve.add_argument("--draft", type=Path, required=True)
    approve.add_argument("--output", type=Path, required=True)
    attest = sub.add_parser(
        "attest-owner", help="independent observer signs reviewed real native proofs"
    )
    _pins(attest)
    _key_arg(attest)
    _proof_args(attest)
    attest.add_argument("--approved-plan", type=Path, required=True)
    attest.add_argument("--owner-identity", required=True)
    attest.add_argument("--output", type=Path, required=True)
    release = sub.add_parser(
        "approve-release", help="operator reviews actual separate native observer proof"
    )
    _pins(release)
    _key_arg(release)
    _proof_args(release)
    release.add_argument("--approved-plan", type=Path, required=True)
    release.add_argument("--attestation", type=Path, required=True)
    release.add_argument("--output", type=Path, required=True)
    verify = sub.add_parser(
        "verify-offline", help="verify complete immutable signed strict holdout, no route"
    )
    _pins(verify)
    for name in ("approved-plan", "attestation", "release", "observations", "output"):
        verify.add_argument("--" + name, type=Path, required=True)
    return parser


def run(args: argparse.Namespace) -> None:
    command = args.command
    if command == "create-key":
        _private_directory(args.key, windows_acl_reviewed=args.windows_directory_acl_reviewed)
        require(
            not args.key.exists()
            and not args.public_output.exists()
            and args.key.resolve() != args.public_output.resolve(),
            "Do not replace an existing key or descriptor",
        )
        _confirm("CREATE", args.role)
        first = getpass.getpass("New local encryption passphrase (minimum 16 characters): ")
        second = getpass.getpass("Confirm passphrase: ")
        require(
            first == second and len(first) >= 16, "Encryption passphrases differ or are too short"
        )
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(first.encode()),
        )
        _new_file(args.key, pem)
        descriptor = _key_descriptor(key)
        _publish(args.public_output, descriptor)
        print(canonical_json({"public_fingerprint": descriptor["signer_hash"], "enrolled": False}))
        return
    if command == "publish":
        descriptor = _key_descriptor(
            _load_key(args.key, windows_acl_reviewed=args.windows_directory_acl_reviewed)
        )
        _publish(args.public_output, descriptor)
        print(canonical_json({"public_fingerprint": descriptor["signer_hash"], "enrolled": False}))
        return
    operator_pin = _digest(args.operator_pin)
    observer_pin = _digest(args.observer_pin)
    require(operator_pin != observer_pin, "Separate independent public identities required")
    if command == "prepare-plan":
        draft = prepare_plan(
            _json(args.profile),
            source_revision=args.revision,
            level=args.level,
            run_nonce=os.urandom(32).hex(),
            operator_public=_json(args.operator_public),
            operator_pin=operator_pin,
            observer_public=_json(args.observer_public),
            observer_pin=observer_pin,
        )
        _publish(args.output, draft)
        print(
            canonical_json(
                {
                    "manifest_sha256": draft["manifest_sha256"],
                    "profile_sha256": draft["manifest"]["profile_sha256"],
                    "authority_granted": False,
                }
            )
        )
        return
    if command == "approve-plan":
        draft = _check_draft(_json(args.draft), operator_pin, observer_pin)
        print(
            canonical_json(
                {
                    "operator_pin": operator_pin,
                    "observer_pin": observer_pin,
                    "manifest_sha256": draft["manifest_sha256"],
                    "scope": draft["manifest"]["profile"],
                    "level": draft["manifest"]["level"],
                }
            )
        )
        _confirm("APPROVE PLAN", draft["manifest_sha256"])
        key = _load_key(args.key, windows_acl_reviewed=args.windows_directory_acl_reviewed)
        _publish(
            args.output,
            approve_plan(
                draft,
                operator_pin=operator_pin,
                observer_pin=observer_pin,
                key=key,
                approved_at=datetime.now(UTC).isoformat(),
            ),
        )
        return
    approved = _json(args.approved_plan)
    trust, manifest = _check_approved(approved, operator_pin, observer_pin)
    if command == "verify-offline":
        result = verify_offline_direct_home_quality(
            trust,
            approved["manifest"],
            _json(args.observations, MAX_RUN_BYTES),
            _json(args.attestation),
            _json(args.release),
            registered_operator_signer_sha256=operator_pin,
        )
        _publish(args.output, result)
        return
    proof_hashes = _proof_hashes({name: getattr(args, name) for name in PROOF_NAMES})
    print(
        canonical_json(
            {
                "operator_pin": operator_pin,
                "observer_pin": observer_pin,
                "manifest_sha256": trust["manifest_sha256"],
                "profile": manifest["profile"],
                "proof_hashes": proof_hashes,
            }
        )
    )
    timestamp = datetime.now(UTC).isoformat()
    if command == "attest-owner":
        statement = owner_statement(
            approved,
            operator_pin=operator_pin,
            observer_pin=observer_pin,
            owner_identity=args.owner_identity,
            proof_hashes=proof_hashes,
            observed_at=timestamp,
        )
        _confirm("ATTEST OWNER", content_hash(statement))
        key = _load_key(args.key, windows_acl_reviewed=args.windows_directory_acl_reviewed)
        _publish(args.output, _sign(key, statement, observer_pin))
    elif command == "approve-release":
        statement = release_statement(
            approved,
            _json(args.attestation),
            operator_pin=operator_pin,
            observer_pin=observer_pin,
            proof_hashes=proof_hashes,
            released_at=timestamp,
        )
        print(canonical_json(statement))
        _confirm("APPROVE OFFLINE RELEASE", content_hash(statement))
        key = _load_key(args.key, windows_acl_reviewed=args.windows_directory_acl_reviewed)
        _publish(args.output, _sign(key, statement, operator_pin))
    else:
        raise InvalidInputError("Unknown direct signing action")


def main() -> None:
    run(_parser().parse_args())


if __name__ == "__main__":
    main()
