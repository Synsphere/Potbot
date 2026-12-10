"""Signed release of a disjoint holdout cohort for a frozen benchmark."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_dataset import atomic_input_identity
from potbot.evaluation.agentic_gold_authentication import (
    _checked_assignment,
    _object,
    _policy,
    _verify,
)
from potbot.evaluation.agentic_model_bench import ModelTarget, RoleSuite
from potbot.evaluation.agentic_qualification_policy import POLICY_KEY, release_qualification_policy
from potbot.evaluation.checked_synthesis_bench import BenchmarkVariant

PROTOCOL_SCHEMA = "potbot.atomic-holdout-protocol/1"
RELEASE_SCHEMA = "potbot.atomic-holdout-release/1"


def prepare_holdout_protocol(
    development: RoleSuite,
    models: list[ModelTarget],
    *,
    variants: tuple[BenchmarkVariant, ...],
    repeat: int,
    shuffle_seed: int,
    execution_order: str,
    assignment: object,
    trust: object,
    qualification: object = None,
) -> dict[str, Any]:
    """Bind the development matrix and opaque gold commitment without opening it."""
    from potbot.evaluation.agentic_experiments import _EVIDENCE, freeze_atomic_experiment

    policy = _policy(trust)
    bound = _checked_assignment(assignment, policy)
    if any(case.split != "development" for case in development.cases):
        raise InvalidInputError("Holdout protocol requires a separate development-only suite")
    if any(model.backend == "hosted" for model in models):
        raise InvalidInputError("Protected holdouts require local benchmark targets")
    tuning_plan = freeze_atomic_experiment(
        development,
        models,
        variants=variants,
        repeat=repeat,
        shuffle_seed=shuffle_seed,
        evidence=dict.fromkeys(_EVIDENCE),
        execution_order=execution_order,
    )
    protocol = {
        "schema": PROTOCOL_SCHEMA,
        "workspace_id": policy["workspace_id"],
        "gold_assignment_sha256": content_hash(bound),
        "development_plan_sha256": tuning_plan["plan_sha256"],
    }
    if qualification is not None:
        approved = release_qualification_policy(qualification, models, variants, policy)
        protocol["qualification_policy_sha256"] = content_hash(approved)
    return protocol


def holdout_release_message(protocol: dict[str, Any]) -> str:
    """Exact statement signed by the independently pinned gold reviewer."""
    return f"Potbot atomic holdout release v1\n{canonical_json(protocol)}\n"


def authenticate_holdout_release(
    suite: RoleSuite,
    models: list[ModelTarget],
    *,
    variants: tuple[BenchmarkVariant, ...],
    repeat: int,
    shuffle_seed: int,
    execution_order: str,
    evidence: dict[str, Any],
    gold: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Admit the exact private cohort for this signed protocol and reject known overlap."""
    release = evidence.get("holdout_release")
    development = evidence.get("holdout_development_suite")
    if release is None and development is None:
        return None
    if release is None or development is None or gold is None:
        raise InvalidInputError(
            "Holdouts require a development suite, release and authenticated gold"
        )

    declared = _object(release, {"schema", "protocol_sha256", "reviewer"}, "holdout release")
    tuning = RoleSuite.from_dict(development)
    if any(case.split != "holdout" for case in suite.cases) or {
        atomic_input_identity(case) for case in suite.cases
    }.intersection(atomic_input_identity(case) for case in tuning.cases):
        raise InvalidInputError("Protected holdout cases must be disjoint from development inputs")

    trust = evidence["gold_trust"]
    protocol = prepare_holdout_protocol(
        tuning,
        models,
        variants=variants,
        repeat=repeat,
        shuffle_seed=shuffle_seed,
        execution_order=execution_order,
        assignment=evidence["gold_authentication"]["assignment"],
        trust=trust,
        qualification=evidence.get(POLICY_KEY),
    )
    protocol_sha256 = content_hash(protocol)
    if declared["schema"] != RELEASE_SCHEMA or declared["protocol_sha256"] != protocol_sha256:
        raise InvalidInputError("Holdout release differs from the frozen protocol")
    reviewer = _policy(trust)["reviewer"]["signer_sha256"]
    _verify(declared["reviewer"], reviewer, holdout_release_message(protocol), "holdout release")
    if "qualification_policy_sha256" in protocol:
        qualification = evidence[POLICY_KEY]
        specialist = qualification["specialist"]
        if not (
            max(specialist["minimum_cases"], qualification["reviewer"]["minimum_pairs"])
            <= len(suite.cases)
            <= 100
            and all(
                case.role == specialist["role"]
                and (case.context or {}).get("atomic_kind") == specialist["atomic_kind"]
                and case.grader != "json_shape"
                for case in suite.cases
            )
        ):
            raise InvalidInputError("Protected cohort differs from the released objective study")
    return {
        "protocol_sha256": protocol_sha256,
        "release_sha256": content_hash(declared),
        "reviewer_signer_sha256": reviewer,
        "development_suite_sha256": tuning.identity,
        "holdout_cases": len(suite.cases),
        **(
            {"qualification_policy_sha256": protocol["qualification_policy_sha256"]}
            if "qualification_policy_sha256" in protocol
            else {}
        ),
    }


def verify_holdout_custody(
    custody: Path, *, inputs: list[Path], output_directories: list[Path]
) -> None:
    """Require an evaluator-owned POSIX directory with private ordinary inputs."""
    if os.name != "posix" or os.geteuid() == 0:
        raise InvalidInputError("Protected evaluation requires a non-root POSIX evaluator")
    root = custody.absolute()
    owner = os.geteuid()
    metadata = root.stat()
    if (
        root.resolve(strict=True) != root
        or not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != owner
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise InvalidInputError("Holdout custody requires an evaluator-owned mode-0700 directory")

    for parent in root.parents:
        metadata = parent.stat()
        if metadata.st_uid not in (0, owner) or (
            metadata.st_mode & 0o022 and not metadata.st_mode & stat.S_ISVTX
        ):
            raise InvalidInputError("Holdout custody has an untrusted parent directory")

    for path in (*inputs, *output_directories):
        absolute = path.absolute()
        if absolute.resolve(strict=True) != absolute or not absolute.is_relative_to(root):
            raise InvalidInputError("Protected evidence must stay within the custody directory")
    for path in inputs:
        metadata = path.stat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != owner
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_nlink != 1
        ):
            raise InvalidInputError("Protected inputs must be private ordinary files without links")
    for directory in output_directories:
        if not directory.is_dir():
            raise InvalidInputError("Protected outputs require existing custody directories")
