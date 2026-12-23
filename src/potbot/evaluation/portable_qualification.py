"""Transfer model-quality evidence only with independently verified runner equivalence.

This is a report, not a dispatch grant. It never migrates device measurements,
private prompts, credentials, active routing policies, or resource reservations.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_model_bench import RoutingTargets, _wilson_lower
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.routing_probes import LEVELS, sample_size
from potbot.models.registry import DeploymentSpec

_HASH = re.compile(r"[0-9a-f]{64}\Z")
SOURCE_SCHEMA = "potbot.quality-observations/1"
PAIR_SCHEMA = "potbot.runner-equivalence-observations/1"
TRUST_SCHEMA = "potbot.portable-quality-trust/1"
MINIMUM_EQUIVALENCE_CASES = 24
MAXIMUM_CASES = 576


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise InvalidInputError("Expected an immutable SHA-256 digest")
    return value


def quality_scope(
    source: DeploymentSpec,
    *,
    workspace_id: UUID,
    role: str,
    difficulty: str,
    suite_sha256: str,
    grader_sha256: str,
    sampling_sha256: str,
    output_limit: int,
    response_schema: str,
) -> dict[str, Any]:
    if (
        not isinstance(workspace_id, UUID)
        or role not in MODEL_ROLES
        or role not in source.roles
        or difficulty not in LEVELS
        or response_schema not in source.response_schemas
        or type(output_limit) is not int
        or not 1 <= output_limit <= source.max_output_tokens
    ):
        raise InvalidInputError("Invalid model-quality workload scope")
    return {
        "workspace_id": str(workspace_id),
        "model_configuration_sha256": source.model_configuration_fingerprint,
        "role": role,
        "difficulty": difficulty,
        "suite_sha256": _hash(suite_sha256),
        "grader_sha256": _hash(grader_sha256),
        "sampling_sha256": _hash(sampling_sha256),
        "output_limit": output_limit,
        "response_schema": response_schema,
    }


def _time(value: object, *, now: datetime, days: int) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise InvalidInputError("Observation needs an explicit UTC timestamp")
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        raise InvalidInputError("Observation timestamp is invalid") from None
    if stamp.tzinfo is None or stamp.utcoffset() != timedelta(0):
        raise InvalidInputError("Observation must use UTC")
    if not now - timedelta(days=days) <= stamp <= now:
        raise InvalidInputError("Observation is stale or future-dated")
    return stamp


def observation_message(statement: object) -> str:
    if not isinstance(statement, dict) or statement.get("schema") not in (
        SOURCE_SCHEMA,
        PAIR_SCHEMA,
    ):
        raise InvalidInputError("Unknown portable observation schema")
    message = canonical_json(statement)
    if len(message.encode("utf-8")) > 256 * 1024:
        raise InvalidInputError("Portable observations exceed the evidence bound")
    return f"Potbot portable model quality v1\n{message}\n"


def _ids(value: object, minimum: int, maximum: int) -> list[str]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise InvalidInputError("Frozen case manifest has an invalid count")
    ids = [_hash(item) for item in value]
    require(len(set(ids)) == len(ids), "Frozen case identities must be distinct")
    return ids


def _observed(rows: object, ids: list[str], *, paired: bool) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or len(rows) != len(ids):
        raise InvalidInputError("Observations must cover the complete frozen case manifest")
    keys = (
        {"case_sha256", "source_passed", "target_passed"} if paired else {"case_sha256", "passed"}
    )
    result = []
    for expected, row in zip(ids, rows, strict=True):
        packet = fields(row, keys, "case observation")
        require(packet["case_sha256"] == expected, "Observed case differs from frozen order")
        require(
            all(type(packet[k]) is bool for k in keys - {"case_sha256"}),
            "Case verdict must be boolean",
        )
        result.append(packet)
    return result


def verify_portable_quality(
    source: DeploymentSpec,
    target: DeploymentSpec,
    trust: object,
    full_observation: object,
    equivalence_observation: object,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Verify exact source quality and a disjoint paired runtime compatibility check.

    Trust is operator-owned, pre-registered before testing. The assessor and
    independent compatibility observer are separately pinned. A passing report
    is portable model-quality evidence, not target deployment qualification.
    """
    current = now if now is not None else datetime.now(UTC)
    if not isinstance(current, datetime) or current.utcoffset() != timedelta(0):
        raise InvalidInputError("Verification requires UTC time")
    policy = fields(
        trust,
        {
            "schema",
            "scope",
            "source_deployment_sha256",
            "target_deployment_sha256",
            "source_runtime_sha256",
            "target_runtime_sha256",
            "assessor_signer_sha256",
            "equivalence_signer_sha256",
            "source_case_ids",
            "equivalence_case_ids",
        },
        "portable trust",
    )
    require(policy["schema"] == TRUST_SCHEMA, "Unknown portable trust schema")
    require(source.fingerprint != target.fingerprint, "Equivalence needs distinct deployments")
    require(
        source.model_configuration_fingerprint == target.model_configuration_fingerprint,
        "Effective model configuration differs between deployments",
    )
    require(
        policy["source_deployment_sha256"] == source.fingerprint
        and policy["target_deployment_sha256"] == target.fingerprint,
        "Deployment identity differs",
    )
    for key in (
        "source_runtime_sha256",
        "target_runtime_sha256",
        "assessor_signer_sha256",
        "equivalence_signer_sha256",
    ):
        _hash(policy[key])
    require(
        policy["assessor_signer_sha256"] != policy["equivalence_signer_sha256"],
        "Quality assessor and equivalence observer must be independent",
    )
    scope = fields(
        policy["scope"],
        {
            "workspace_id",
            "model_configuration_sha256",
            "role",
            "difficulty",
            "suite_sha256",
            "grader_sha256",
            "sampling_sha256",
            "output_limit",
            "response_schema",
        },
        "quality scope",
    )
    try:
        workspace = UUID(scope["workspace_id"])
    except (TypeError, ValueError, AttributeError):
        raise InvalidInputError("Invalid workspace identity") from None
    require(
        scope
        == quality_scope(
            source,
            workspace_id=workspace,
            role=scope["role"],
            difficulty=scope["difficulty"],
            suite_sha256=scope["suite_sha256"],
            grader_sha256=scope["grader_sha256"],
            sampling_sha256=scope["sampling_sha256"],
            output_limit=scope["output_limit"],
            response_schema=scope["response_schema"],
        ),
        "Quality scope differs",
    )
    threshold = RoutingTargets().target(scope["difficulty"])
    expected_n = sample_size(threshold)
    source_ids = _ids(policy["source_case_ids"], expected_n, expected_n)
    pair_ids = _ids(policy["equivalence_case_ids"], MINIMUM_EQUIVALENCE_CASES, MAXIMUM_CASES)
    require(
        not set(source_ids) & set(pair_ids), "Equivalence cases must be disjoint from qualification"
    )
    trust_sha = content_hash(policy)
    src = fields(full_observation, {"statement", "proof"}, "full signed observation")
    full = fields(
        src["statement"],
        {"schema", "trust_sha256", "deployment_sha256", "runtime_sha256", "completed_at", "rows"},
        "quality statement",
    )
    require(
        full["schema"] == SOURCE_SCHEMA
        and full["trust_sha256"] == trust_sha
        and full["deployment_sha256"] == source.fingerprint
        and full["runtime_sha256"] == policy["source_runtime_sha256"],
        "Source observation is outside trust scope",
    )
    full_time = _time(full["completed_at"], now=current, days=90)
    original = _observed(full["rows"], source_ids, paired=False)
    _verify(
        src["proof"],
        policy["assessor_signer_sha256"],
        observation_message(full),
        "quality assessor",
    )
    passed = sum(row["passed"] for row in original)
    lower = _wilson_lower(passed, len(source_ids))
    pair = fields(equivalence_observation, {"statement", "proof"}, "paired signed observation")
    paired = fields(
        pair["statement"],
        {
            "schema",
            "trust_sha256",
            "source_observation_sha256",
            "source_deployment_sha256",
            "target_deployment_sha256",
            "source_runtime_sha256",
            "target_runtime_sha256",
            "completed_at",
            "rows",
        },
        "paired statement",
    )
    require(
        paired["schema"] == PAIR_SCHEMA
        and paired["trust_sha256"] == trust_sha
        and paired["source_observation_sha256"] == content_hash(src)
        and paired["source_deployment_sha256"] == source.fingerprint
        and paired["target_deployment_sha256"] == target.fingerprint
        and paired["source_runtime_sha256"] == policy["source_runtime_sha256"]
        and paired["target_runtime_sha256"] == policy["target_runtime_sha256"],
        "Paired observation is outside trust scope",
    )
    pair_time = _time(paired["completed_at"], now=current, days=30)
    require(pair_time >= full_time, "Equivalence cannot predate the source quality observation")
    rows = _observed(paired["rows"], pair_ids, paired=True)
    _verify(
        pair["proof"],
        policy["equivalence_signer_sha256"],
        observation_message(paired),
        "equivalence observer",
    )
    equivalent = all(r["source_passed"] and r["target_passed"] for r in rows)
    return {
        "schema": "potbot.portable-quality-report/1",
        "scope": scope,
        "trust_sha256": trust_sha,
        "source_deployment_sha256": source.fingerprint,
        "target_deployment_sha256": target.fingerprint,
        "source_observation_sha256": content_hash(src),
        "equivalence_observation_sha256": content_hash(pair),
        "source_passed": passed,
        "source_total": len(source_ids),
        "source_lower_95": lower,
        "target_percent": threshold,
        "source_quality_passes": lower >= threshold / 100,
        "pair_total": len(pair_ids),
        "pair_both_passed": sum(r["source_passed"] and r["target_passed"] for r in rows),
        "runtime_compatibility_passes": equivalent,
        "portable_quality_evidence": equivalent and lower >= threshold / 100,
        "target_deployment_qualified": False,
        "dispatch_granted": False,
        "resource_measurements_transferred": False,
        "qualification_limit": "Independent target resource, availability, disclosure and execution admission remain required.",
    }


def deployment_from_document(document: object) -> DeploymentSpec:
    """Decode the existing exact deployment document, rejecting lossy conversions."""
    if not isinstance(document, dict):
        raise InvalidInputError("Invalid deployment document")
    packet = dict(document)
    try:
        profile = packet.pop("resource_profile")
        prompts = packet.pop("prompt_versions")
        roles = packet.pop("roles")
        schemas = packet.pop("response_schemas")
        if (
            not isinstance(prompts, dict)
            or not isinstance(roles, list)
            or not isinstance(schemas, list)
        ):
            raise TypeError
        spec = DeploymentSpec(
            **packet,
            resource_profile_json=canonical_json(profile),
            prompt_versions=tuple(prompts.items()),
            roles=tuple(roles),
            response_schemas=tuple(schemas),
        )
    except (TypeError, KeyError, AttributeError):
        raise InvalidInputError("Invalid deployment document") from None
    require(spec.to_dict() == document, "Deployment document is not canonical")
    return spec


def main() -> int:
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Verify independent portable model quality evidence"
    )
    for name in ("source", "target", "trust", "quality", "equivalence"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()

    def read(path: Path) -> Any:
        def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise InvalidInputError("Evidence document contains duplicate keys")
                result[key] = value
            return result

        with path.open("rb") as stream:
            raw = stream.read(512 * 1024 + 1)
        require(len(raw) <= 512 * 1024, "Evidence document exceeds input bound")
        return json.loads(raw, object_pairs_hook=unique)

    report = verify_portable_quality(
        deployment_from_document(read(args.source)),
        deployment_from_document(read(args.target)),
        read(args.trust),
        read(args.quality),
        read(args.equivalence),
    )
    print(canonical_json(report))
    return 0 if report["portable_quality_evidence"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
