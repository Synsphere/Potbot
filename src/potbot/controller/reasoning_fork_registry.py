"""Operator-owned exact composite approvals, not individual model grants."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.controller.reasoning_fork import (
    ForkCaseGrade,
    ForkModel,
    ForkQualification,
    ForkRecipe,
    qualify_fork,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_evidence import Candidate
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.models.hosted_policy import HostedPolicy


def fork_contract(role: str) -> str:
    return content_hash(
        {
            "schema": "potbot-reasoning-fork-contract/v1",
            "node_role": role,
            "prompt_variant": "generic",
            "validator": "validate_reasoning_output/v1",
        }
    )


def configuration(
    candidate: Candidate,
    policy: HostedPolicy,
    specialization: str,
    options: Mapping[str, Any],
    max_output_tokens: int,
    io_profile: str = "raw-v1",
) -> str:
    value = {
        "schema": "potbot-fork-configuration/v1",
        "profile": candidate.profile,
        "rule": policy.rule(candidate.provider, candidate.name, specialization).to_dict(),
        "policy": policy.fingerprint,
        "temperature": options.get("temperature"),
        "top_p": options.get("top_p"),
        "response_format": "text",
        "max_output_tokens": max_output_tokens,
    }
    if io_profile != "raw-v1":
        value["io_profile"] = io_profile
    return content_hash(value)


@dataclass(frozen=True)
class ApprovedFork:
    recipe: ForkRecipe
    qualification: ForkQualification
    workspace_id: str
    principal_id: str
    expires_at: float

    def current(self, context: WorkspaceContext) -> bool:
        return (
            self.workspace_id == str(context.workspace_id)
            and self.principal_id == str(context.principal_id)
            and self.expires_at > time.time()
            and self.qualification.qualified
        )


@dataclass(frozen=True)
class LiveFork:
    approval: ApprovedFork
    routes: tuple[dict[str, Any], ...]


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for k, v in pairs:
        if k in result:
            raise InvalidInputError("Duplicate fork registry field")
        result[k] = v
    return result


def read_forks(path: Path) -> tuple[ApprovedFork, ...]:
    if path.is_symlink():
        raise InvalidInputError("Fork registry may not be a symlink")
    try:
        with path.open("rb") as stream:
            raw = stream.read(8_388_609)
    except FileNotFoundError:
        return ()
    try:
        if len(raw) > 8_388_608:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique)
        if (
            type(data) is not dict
            or set(data) != {"schema_version", "approvals"}
            or data["schema_version"] != 1
        ):
            raise ValueError
        if not isinstance(data["approvals"], list) or len(data["approvals"]) > 64:
            raise ValueError
        result = []
        for entry in data["approvals"]:
            if set(entry) != {
                "recipe",
                "suite_sha256",
                "expected_case_ids",
                "grades",
                "evidence_sha256",
                "workspace_id",
                "principal_id",
                "expires_at",
            }:
                raise ValueError
            values = dict(entry["recipe"])
            for key in ("left", "right", "adjudicator"):
                values[key] = ForkModel(**values[key])
            extras = values.get("additional_branches", [])
            if not isinstance(extras, (list, tuple)):
                raise ValueError
            values["additional_branches"] = tuple(ForkModel(**m) for m in extras)
            recipe = ForkRecipe(**values)
            qualification = qualify_fork(
                recipe,
                suite_sha256=entry["suite_sha256"],
                expected_case_ids=entry["expected_case_ids"],
                grades=[ForkCaseGrade(**row) for row in entry["grades"]],
            )
            if (
                not qualification.qualified
                or qualification.evidence_sha256 != entry["evidence_sha256"]
            ):
                raise ValueError
            if not all(isinstance(entry[k], str) for k in ("workspace_id", "principal_id")):
                raise ValueError
            expires = entry["expires_at"]
            if type(expires) not in (int, float) or not 0 < expires < 2**53:
                raise ValueError
            result.append(
                ApprovedFork(
                    recipe, qualification, entry["workspace_id"], entry["principal_id"], expires
                )
            )
        if len({e.recipe.digest for e in result}) != len(result):
            raise ValueError
        return tuple(result)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise InvalidInputError("Invalid operator model-forks.json approval registry") from None


def matching_member(
    context: WorkspaceContext,
    candidates: list[Candidate],
    member: ForkModel,
    policy: HostedPolicy,
    specialization: str,
    options: Mapping[str, Any],
    max_output_tokens: int,
) -> Candidate | None:
    for candidate in candidates:
        if (
            candidate.provider == member.provider
            and candidate.name == member.model
            and candidate.granted
            and specialization in candidate.roles
            and route_runtime_identity(context, candidate) == member.runtime_sha256
            and configuration(
                candidate, policy, specialization, options, max_output_tokens, member.io_profile
            )
            == member.configuration_sha256
        ):
            return candidate
    return None
