"""Cryptographic fixtures for the authenticated blind gold exchange."""

from __future__ import annotations

import base64
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_candidate_dataset import (
    gold_review_request,
    prepare_candidate_package,
)
from potbot.evaluation.agentic_gold_authentication import (
    AUTHENTICATION_SCHEMA,
    TRUST_SCHEMA,
    authenticate_gold_review,
    author_signing_message,
    prepare_gold_assignment,
    reviewer_signing_message,
)
from potbot.evaluation.agentic_model_bench import ModelTarget, RoleCase, RoleSuite
from potbot.evaluation.agentic_reference import REFERENCE_MODEL, reference_identity
from potbot.security.public import public_identity_descriptor
from scripts import benchmark_agentic_models as cli


@pytest.fixture
def candidate():
    case = RoleCase(
        "success",
        "status",
        "Classify the process receipt.",
        "json_subset",
        {"status": "succeeded"},
        context={
            "atomic_kind": "check_exit_status",
            "reference_input": {"state": "completed", "exit_code": 0},
        },
    )
    suite = RoleSuite("signed-blind-fixture", (case,))
    provenance = {
        "author_id": "fixture-author",
        "licence": "Synthetic test fixture",
        "source": "Authorship and transport regression fixture",
        "exposure": "declared_private_candidate",
    }
    controls = {
        "schema": "potbot.atomic-oracle-controls/1",
        "cases": [
            {
                "case_id": "success",
                "positive_response": '{"status":"succeeded"}',
                "negative_responses": ['{"status":"failed"}'],
            }
        ],
    }
    return suite, prepare_candidate_package(suite, provenance, controls), provenance, controls


def _proof(key: Ed25519PrivateKey, identity: dict, message: str) -> dict:
    signature = key.sign(message.encode("utf-8"))
    return {"identity": identity, "signature": base64.b64encode(signature).decode("ascii")}


@pytest.fixture
def exchange(candidate):
    _, package, _, _ = candidate
    author, reviewer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    author_id = public_identity_descriptor(author.public_key().public_bytes_raw())
    reviewer_id = public_identity_descriptor(reviewer.public_key().public_bytes_raw())
    trust = {
        "schema": TRUST_SCHEMA,
        "workspace_id": "22d6c297-7952-5360-9688-a4c0de1955fc",
        "author": {"id": "fixture-author", "signer_sha256": author_id["signer_hash"]},
        "reviewer": {"id": "fixture-reviewer", "signer_sha256": reviewer_id["signer_hash"]},
    }
    request = gold_review_request(package)
    review = {
        "schema": "potbot.atomic-gold-review/1",
        "input_manifest_sha256": request["input_manifest_sha256"],
        "reviewer_id": "fixture-reviewer",
        "source": "Synthetic signed answer",
        "answers": [
            {
                "case_id": "success",
                "verdict": "resolved",
                "expected": {"status": "succeeded"},
                "rationale": "The completed process returned zero.",
            }
        ],
    }
    return trust, request, review, author, author_id, reviewer, reviewer_id


def _sign(package: dict, exchange: tuple) -> dict:
    trust, request, review, author, author_id, reviewer, reviewer_id = exchange
    assignment, opening = prepare_gold_assignment(package, trust)
    author_proof = _proof(author, author_id, author_signing_message(assignment, trust))
    reviewer_message = reviewer_signing_message(assignment, trust, request, review, author_proof)
    return {
        "schema": AUTHENTICATION_SCHEMA,
        "assignment": assignment,
        "opening": opening,
        "author": author_proof,
        "reviewer": _proof(reviewer, reviewer_id, reviewer_message),
    }


def test_commitment_and_blind_request_omit_private_gold(candidate, exchange):
    _, package, _, _ = candidate
    trust, request, review, *_ = exchange
    proof = _sign(package, exchange)
    public_material = canonical_json([request, proof["assignment"], proof["author"]])
    for private in (package["package_sha256"], proof["opening"], '"expected"', "succeeded"):
        assert private not in public_material
    assert prepare_gold_assignment(package, trust)[0] != proof["assignment"]
    report = authenticate_gold_review(package, review, trust, proof)
    assert report["reviewer_identity_authenticated"] is True
    assert report["authentication"]["agreement_authenticated"] is True
    assert (
        report["secret_holdout"] is report["qualified"] is report["independently_reviewed"] is False
    )
    assert report["automatic_routing_changes"] == 0


@pytest.mark.parametrize(
    "mutation", ["opening", "answer", "workspace", "author_key", "same_key", "labels"]
)
def test_substitution_cannot_turn_into_authenticated_gold(candidate, exchange, mutation):
    suite, package, provenance, controls = candidate
    trust, _, review, *_ = exchange
    proof = _sign(package, exchange)
    if mutation == "opening":
        proof["opening"] = "00" * 32
    elif mutation == "answer":
        review["answers"][0]["rationale"] += " altered"
    elif mutation == "workspace":
        trust["workspace_id"] = "5cdc9709-ef99-4e95-ab0b-705dc70cefae"
    elif mutation == "author_key":
        proof["author"] = proof["reviewer"]
    elif mutation == "same_key":
        trust["reviewer"]["signer_sha256"] = trust["author"]["signer_sha256"]
    else:
        changed = replace(suite.cases[0], expected={"status": "running"})
        controls["cases"][0]["positive_response"] = '{"status":"running"}'
        package = prepare_candidate_package(replace(suite, cases=(changed,)), provenance, controls)
        assert (
            gold_review_request(package)["input_manifest_sha256"] == review["input_manifest_sha256"]
        )
    with pytest.raises(InvalidInputError):
        authenticate_gold_review(package, review, trust, proof)


def test_signed_disagreement_remains_a_disagreement(candidate, exchange):
    _, package, _, _ = candidate
    trust, _, review, *_ = exchange
    review["answers"][0]["expected"] = {"status": "running"}
    report = authenticate_gold_review(package, review, trust, _sign(package, exchange))
    assert report["status"] == "conflicting_gold"
    assert report["reviewer_identity_authenticated"] is True
    assert report["authentication"]["agreement_authenticated"] is False


def test_cli_freezes_executes_and_rechecks_the_authenticated_review(
    tmp_path: Path, candidate, exchange
):
    suite, package, _, _ = candidate
    trust, _, review, author, author_id, reviewer, reviewer_id = exchange
    target = ModelTarget(
        "reference", REFERENCE_MODEL, "deterministic", ("status",), reference_identity()
    )

    def write(name: str, value: object) -> str:
        path = tmp_path / f"{name}.json"
        path.write_text(canonical_json(value), encoding="utf-8")
        return str(path)

    package_path = write("candidate", package)
    trust_path = write("trust", trust)
    review_path = write("review", review)
    prepared = tmp_path / "prepared"
    assert (
        cli.main(
            [
                "prepare-atomic-gold-assignment",
                "--candidate-package",
                package_path,
                "--gold-trust",
                trust_path,
                "--output-dir",
                str(prepared),
            ]
        )
        == 0
    )
    author_proof = _proof(author, author_id, (prepared / "author-message.txt").read_text())
    author_path = write("author", author_proof)
    reply = tmp_path / "reviewer-message.txt"
    assert (
        cli.main(
            [
                "prepare-atomic-gold-response",
                "--gold-assignment",
                str(prepared / "gold-assignment.json"),
                "--gold-trust",
                trust_path,
                "--review-request",
                str(prepared / "review-request.json"),
                "--gold-review",
                review_path,
                "--author-proof",
                author_path,
                "--output",
                str(reply),
            ]
        )
        == 0
    )
    proof = {
        "schema": AUTHENTICATION_SCHEMA,
        "assignment": json.loads((prepared / "gold-assignment.json").read_bytes()),
        **json.loads((prepared / "private-opening.json").read_bytes()),
        "author": author_proof,
        "reviewer": _proof(reviewer, reviewer_id, reply.read_text()),
    }
    proof_path = write("authentication", proof)
    common = [
        "--suite",
        write("suite", package["suite"]),
        "--models",
        write("models", {"schema_version": 1, "models": [asdict(target)]}),
        "--candidate-package",
        package_path,
        "--gold-review",
        review_path,
        "--gold-trust",
        trust_path,
        "--gold-authentication",
        proof_path,
    ]
    plan = tmp_path / "plan.json"
    assert (
        cli.main(["prepare-experiment", *common, "--variants", "generic", "--output", str(plan)])
        == 0
    )
    exact_plan = json.loads(plan.read_bytes())
    assert exact_plan["evidence_sha256"]["gold_authentication"]
    assert proof["opening"] not in canonical_json(exact_plan)
    assert (
        cli.main(["preflight", *common, "--variants", "generic", "--experiment-plan", str(plan)])
        == 0
    )
    results = tmp_path / "results"
    run_args = [
        "run",
        *common,
        "--variants",
        "generic",
        "--experiment-plan",
        str(plan),
        "--store-text",
        "--output-dir",
        str(results),
    ]
    assert cli.main(run_args) == 0
    report_path = next(results.glob("*/report.json"))
    report = json.loads(report_path.read_bytes())
    assert report["suite_sha256"] == suite.identity
    assert report["candidate_dataset_review"]["authentication"]["agreement_authenticated"]
    audit_path = tmp_path / "audit.json"
    audit_args = [
        "audit-experiment",
        *common,
        "--experiment-plan",
        str(plan),
        "--results",
        str(report_path),
        "--output",
        str(audit_path),
    ]
    assert cli.main(audit_args) == 0
    audit = json.loads(audit_path.read_bytes())
    assert audit["authenticated_gold_review"] == report["candidate_dataset_review"]
    assert "holdout_isolation" in audit["unknown_measurements"]
    report["candidate_dataset_review"]["reviewer_identity_authenticated"] = False
    report_path.write_text(canonical_json(report), encoding="utf-8")
    with pytest.raises(SystemExit, match="2"):
        cli.main(audit_args)
