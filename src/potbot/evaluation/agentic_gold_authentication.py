"""Authenticate a blind gold assignment and its answer without exposing the proposed gold."""

from __future__ import annotations

import re
import secrets
from typing import Any
from uuid import UUID

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_candidate_dataset import (
    audit_candidate_review,
    candidate_package,
    gold_review_request,
)
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.security.public import _base64, _verify_ed25519, verify_public_identity

TRUST_SCHEMA = "potbot.atomic-gold-trust/1"
ASSIGNMENT_SCHEMA = "potbot.atomic-gold-assignment/1"
AUTHENTICATION_SCHEMA = "potbot.atomic-gold-authentication/1"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}\Z")


def _object(value: object, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise InvalidInputError(f"Invalid gold {label} fields")
    return value


def _hash(value: object, label: str) -> str:
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise InvalidInputError(f"Invalid gold {label} digest")
    return value


def _policy(raw: object) -> dict[str, Any]:
    policy = _object(raw, {"schema", "workspace_id", "author", "reviewer"}, "trust policy")
    workspace = policy["workspace_id"]
    try:
        valid_workspace = isinstance(workspace, str) and str(UUID(workspace)) == workspace
    except ValueError:
        valid_workspace = False
    if policy["schema"] != TRUST_SCHEMA or not valid_workspace:
        raise InvalidInputError("Gold trust requires a canonical workspace identity")
    for role in ("author", "reviewer"):
        entry = _object(policy[role], {"id", "signer_sha256"}, role)
        if not isinstance(entry["id"], str) or _ID.fullmatch(entry["id"]) is None:
            raise InvalidInputError(f"Invalid gold {role} identity")
        _hash(entry["signer_sha256"], f"{role} identity pin")
    if (
        policy["author"]["id"].casefold() == policy["reviewer"]["id"].casefold()
        or policy["author"]["signer_sha256"] == policy["reviewer"]["signer_sha256"]
    ):
        raise InvalidInputError("Gold author and reviewer require distinct pinned identities")
    return policy


def _assignment(package: dict[str, Any], policy: dict[str, Any], opening: object) -> dict[str, Any]:
    if package["provenance"]["author_id"] != policy["author"]["id"]:
        raise InvalidInputError("Candidate author differs from the pinned gold author")
    trust_digest = content_hash(policy)
    commitment = content_hash(
        {
            "schema": "potbot.atomic-gold-commitment/1",
            "package_sha256": package["package_sha256"],
            "trust_sha256": trust_digest,
            "opening": _hash(opening, "private commitment opening"),
        }
    )
    return {
        "schema": ASSIGNMENT_SCHEMA,
        "workspace_id": policy["workspace_id"],
        "trust_sha256": trust_digest,
        "input_manifest_sha256": content_hash(package["review_input"]),
        "package_commitment": commitment,
    }


def prepare_gold_assignment(document: object, trust: object) -> tuple[dict[str, Any], str]:
    """Create a public commitment and an opening that stays with the private candidate."""
    _, package = candidate_package(document)
    opening = secrets.token_hex(32)
    return _assignment(package, _policy(trust), opening), opening


def _checked_assignment(value: object, policy: dict[str, Any]) -> dict[str, Any]:
    assignment = _object(
        value,
        {"schema", "workspace_id", "trust_sha256", "input_manifest_sha256", "package_commitment"},
        "assignment",
    )
    if (
        assignment["schema"] != ASSIGNMENT_SCHEMA
        or assignment["workspace_id"] != policy["workspace_id"]
        or assignment["trust_sha256"] != content_hash(policy)
    ):
        raise InvalidInputError("Gold assignment is outside the pinned trust scope")
    _hash(assignment["input_manifest_sha256"], "assignment inputs")
    _hash(assignment["package_commitment"], "assignment commitment")
    return assignment


def author_signing_message(assignment: object, trust: object) -> str:
    """Exact UTF-8 statement to sign with the pinned author key."""
    checked = _checked_assignment(assignment, _policy(trust))
    return f"Potbot atomic gold author v1\n{canonical_json(checked)}\n"


def _verify(proof: object, pin: str, message: str, role: str) -> None:
    item = _object(proof, {"identity", "signature"}, f"{role} proof")
    identity = verify_public_identity(item["identity"], expected_signer_hash=pin)
    label = f"gold {role}"
    signature = _base64(item["signature"], 64, label)
    _verify_ed25519(identity.public_key, signature, message.encode("utf-8"), label)


def reviewer_signing_message(
    assignment: object,
    trust: object,
    blind_request: object,
    review: object,
    author_proof: object,
) -> str:
    """Verify the author's commitment using only the reviewer-facing artifacts."""
    policy = _policy(trust)
    bound = _checked_assignment(assignment, policy)
    request = _object(
        blind_request, {"schema", "dataset_id", "cases", "input_manifest_sha256"}, "blind request"
    )
    inputs = {key: value for key, value in request.items() if key != "input_manifest_sha256"}
    if (
        request["schema"] != "potbot.atomic-gold-review-input/1"
        or not isinstance(request["cases"], list)
        or any(
            not isinstance(row, dict)
            or set(row) != {"case_id", "role", "task", "context", "grader"}
            for row in request["cases"]
        )
        or request["input_manifest_sha256"] != bound["input_manifest_sha256"]
        or content_hash(inputs) != bound["input_manifest_sha256"]
    ):
        raise InvalidInputError("Gold review request differs from the assigned blind inputs")
    answer = _object(
        review, {"schema", "input_manifest_sha256", "reviewer_id", "source", "answers"}, "review"
    )
    if (
        answer["schema"] != "potbot.atomic-gold-review/1"
        or answer["reviewer_id"] != policy["reviewer"]["id"]
        or answer["input_manifest_sha256"] != bound["input_manifest_sha256"]
    ):
        raise InvalidInputError("Gold answer differs from the assigned reviewer or inputs")
    _verify(
        author_proof,
        policy["author"]["signer_sha256"],
        author_signing_message(bound, policy),
        "author",
    )
    statement = {"assignment_sha256": content_hash(bound), "review_sha256": content_hash(answer)}
    return f"Potbot atomic gold reviewer v1\n{canonical_json(statement)}\n"


def authenticate_gold_review(
    document: object, review: object, trust: object, authentication: object
) -> dict[str, Any]:
    """Open the private commitment and verify distinct author and reviewer signatures."""
    policy = _policy(trust)
    signed = _object(
        authentication, {"schema", "assignment", "opening", "author", "reviewer"}, "authentication"
    )
    if signed["schema"] != AUTHENTICATION_SCHEMA:
        raise InvalidInputError("Unknown gold authentication schema")
    _, package = candidate_package(document)
    bound = _checked_assignment(signed["assignment"], policy)
    if bound != _assignment(package, policy, signed["opening"]):
        raise InvalidInputError("Gold commitment does not open to this private candidate")
    report = audit_candidate_review(package, review)
    review_message = reviewer_signing_message(
        bound, policy, gold_review_request(package), review, signed["author"]
    )
    _verify(signed["reviewer"], policy["reviewer"]["signer_sha256"], review_message, "reviewer")
    return {
        **report,
        "reviewer_identity_authenticated": True,
        "authentication": {
            "trust_sha256": content_hash(policy),
            "authentication_sha256": content_hash(signed),
            "assignment_sha256": content_hash(bound),
            "author_signer_sha256": policy["author"]["signer_sha256"],
            "reviewer_signer_sha256": policy["reviewer"]["signer_sha256"],
            "agreement_authenticated": report["status"] == "declared_agreement",
        },
    }


def authenticated_experiment_review(
    suite: RoleSuite, evidence: dict[str, Any]
) -> dict[str, Any] | None:
    """Use the same checked evidence before freezing, running or auditing an experiment."""
    trust = evidence.get("gold_trust")
    proof = evidence.get("gold_authentication")
    if trust is None and proof is None:
        return None
    package = evidence.get("candidate_package")
    review = evidence.get("gold_review")
    if trust is None or proof is None or package is None or review is None:
        raise InvalidInputError(
            "Authenticated gold requires both pins and proofs, candidate and answer"
        )
    if evidence.get("dataset_card") is not None:
        raise InvalidInputError(
            "Authenticated gold requires a private candidate, not a public card"
        )
    frozen, exact = candidate_package(package)
    if frozen != suite:
        raise InvalidInputError("Authenticated gold belongs to another suite")
    return authenticate_gold_review(exact, review, trust, proof)
