"""Exercise the protected benchmark and audit with signed synthetic evidence."""

from __future__ import annotations

import base64
import json
import os
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_candidate_dataset import (
    gold_review_request,
    prepare_candidate_package,
)
from potbot.evaluation.agentic_deployment_qualification import (
    ReviewerStudy,
    audit_deployment_qualification,
    device_measurement_signing_message,
)
from potbot.evaluation.agentic_gold_authentication import (
    AUTHENTICATION_SCHEMA,
    TRUST_SCHEMA,
    author_signing_message,
    prepare_gold_assignment,
    reviewer_signing_message,
)
from potbot.evaluation.agentic_holdout import RELEASE_SCHEMA
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, RoleCase, RoleSuite
from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment
from potbot.evaluation.agentic_ollama_process import OllamaProcessMemory
from potbot.evaluation.agentic_qualification_policy import POLICY_KEY, POLICY_SCHEMA
from potbot.security.public import public_identity_descriptor
from scripts import benchmark_agentic_models as cli

CORRECT = '{"valid":true,"kind":"object"}'
INCORRECT = '{"valid":false,"kind":"invalid"}'


def _write(path: Path, value: object) -> str:
    path.write_text(canonical_json(value) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return str(path)


def _read(path: str | Path) -> dict:
    return json.loads(Path(path).read_bytes())


def _identity(key: Ed25519PrivateKey) -> dict:
    return public_identity_descriptor(key.public_key().public_bytes_raw())


def _proof(key: Ed25519PrivateKey, message: str) -> dict:
    return {
        "identity": _identity(key),
        "signature": base64.b64encode(key.sign(message.encode())).decode(),
    }


def _holdout() -> tuple[RoleSuite, RoleSuite, dict]:
    cases = tuple(
        RoleCase(
            f"object-{index}",
            "evidence",
            f"Classify the JSON syntax for object {index}.",
            "json_subset",
            {"valid": True, "kind": "object"},
            context={"atomic_kind": "parse_json", "reference_input": {"text": f'{{"n":{index}}}'}},
        )
        for index in range(12)
    )
    suite = RoleSuite("protected-deployment-fixture", cases)
    development = RoleSuite(
        "development-fixture",
        (
            replace(
                cases[-1],
                id="known",
                split="development",
                context={"atomic_kind": "parse_json", "reference_input": {"text": '{"n":42}'}},
            ),
        ),
    )
    package = prepare_candidate_package(
        suite,
        {
            "author_id": "fixture-author",
            "licence": "Synthetic test fixture",
            "source": "Protected deployment benchmark regression",
            "exposure": "declared_private_candidate",
        },
        {
            "schema": "potbot.atomic-oracle-controls/1",
            "cases": [
                {
                    "case_id": case.id,
                    "positive_response": CORRECT,
                    "negative_responses": [INCORRECT],
                }
                for case in cases
            ],
        },
    )
    return suite, development, package


def _gold(suite: RoleSuite, package: dict, reviewer: Ed25519PrivateKey) -> dict:
    author = Ed25519PrivateKey.generate()
    trust = {
        "schema": TRUST_SCHEMA,
        "workspace_id": "22d6c297-7952-5360-9688-a4c0de1955fc",
        "author": {"id": "fixture-author", "signer_sha256": _identity(author)["signer_hash"]},
        "reviewer": {"id": "fixture-reviewer", "signer_sha256": _identity(reviewer)["signer_hash"]},
    }
    request = gold_review_request(package)
    review = {
        "schema": "potbot.atomic-gold-review/1",
        "input_manifest_sha256": request["input_manifest_sha256"],
        "reviewer_id": "fixture-reviewer",
        "source": "Synthetic independent answer key",
        "answers": [
            {
                "case_id": case.id,
                "verdict": "resolved",
                "expected": case.expected,
                "rationale": "A complete JSON object with one number.",
            }
            for case in suite.cases
        ],
    }
    assignment, opening = prepare_gold_assignment(package, trust)
    author_proof = _proof(author, author_signing_message(assignment, trust))
    review_message = reviewer_signing_message(assignment, trust, request, review, author_proof)
    return {
        "candidate_package": package,
        "gold_trust": trust,
        "gold_review": review,
        "gold_authentication": {
            "schema": AUTHENTICATION_SCHEMA,
            "assignment": assignment,
            "opening": opening,
            "author": author_proof,
            "reviewer": _proof(reviewer, review_message),
        },
    }


def _target(name: str, digit: str, role: str) -> ModelTarget:
    return ModelTarget(
        name,
        name,
        "loopback_ollama_v1",
        (role,),
        f"sha256:{digit * 64}",
        base_url="http://127.0.0.1:11438/api",
    )


class _FixtureTransport:
    def __init__(self, *, measure_process_memory=False, **_):
        assert measure_process_memory

    def request(self, model, prompt):
        if model.id == "blind":
            task = json.loads(prompt.user.split("\n", 1)[1])["task"]
            answer = canonical_json({"choice": "A" if f"Candidate A: {CORRECT}" in task else "B"})
        else:
            answer = CORRECT if model.id == "candidate" else INCORRECT
        layer = {"baseline": "d", "candidate": "e", "blind": "f"}[model.id]
        return Generation(
            answer,
            20,
            returned_model=model.model,
            origin="ollama-native-v1-stop",
            ollama_deployment=capture_ollama_deployment(
                model.revision,
                {},
                {},
                process_memory=OllamaProcessMemory(
                    "windows-peak-working-set/v1",
                    "1" * 64,
                    "2" * 64,
                    layer * 64,
                    9 * 1024**2,
                ),
            ),
        )


@pytest.fixture(scope="module")
def study(tmp_path_factory):
    root = tmp_path_factory.mktemp("protected-study")
    custody = root / "custody"
    custody.mkdir(mode=0o700)
    suite, development, package = _holdout()
    gold_key, observer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    evidence = {
        **_gold(suite, package, gold_key),
        "dataset_card": None,
        "deployment_bindings": None,
        "review_bundle": None,
        "holdout_development_suite": json.loads(canonical_json(asdict(development))),
    }
    specialist = [_target("baseline", "a", "evidence"), _target("candidate", "b", "evidence")]
    reviewers = [_target("blind", "c", "judge")]
    policy = {
        "schema": POLICY_SCHEMA,
        "specialist": {
            "baseline": "baseline",
            "candidate": "candidate",
            "atomic_kind": "parse_json",
            "role": "evidence",
            "variant": "generic",
            "minimum_cases": 12,
            "minimum_accuracy_lower_95_bps": 6000,
            "maximum_accuracy_drop_bps": 0,
        },
        "reviewer": {
            "targets_sha256": content_hash([asdict(model) for model in reviewers]),
            "variant": "generic",
            "repeat": 1,
            "shuffle_seed": 11,
            "execution_order": "shuffled",
            "minimum_pairs": 12,
            "minimum_accuracy_lower_95_bps": 6000,
            "maximum_wrong_approvals_bps": 0,
        },
        "device": {
            "scope_sha256": "3" * 64,
            "runtime_sha256": "4" * 64,
            "observer_signer_sha256": _identity(observer)["signer_hash"],
            "maximum_ram_bytes": 4 * 1024**3,
            "maximum_vram_bytes": 1 * 1024**3,
        },
    }
    evidence[POLICY_KEY] = policy
    dev = _write(root / "development.json", evidence["holdout_development_suite"])
    trust = _write(root / "trust.json", evidence["gold_trust"])
    models = _write(
        root / "models.json", {"schema_version": 1, "models": [asdict(m) for m in specialist]}
    )
    policy_arg = _write(custody / "qualification.json", policy)
    protocol_output = root / "protocol.json"
    assert (
        cli.main(
            [
                "prepare-holdout-protocol",
                "--development-suite",
                dev,
                "--models",
                models,
                "--gold-trust",
                trust,
                "--gold-assignment",
                _write(root / "assignment.json", evidence["gold_authentication"]["assignment"]),
                "--deployment-qualification-policy",
                policy_arg,
                "--variants",
                "generic",
                "--output",
                str(protocol_output),
            ]
        )
        == 0
    )
    protocol = _read(protocol_output)
    evidence["holdout_release"] = {
        "schema": RELEASE_SCHEMA,
        "protocol_sha256": content_hash(protocol["protocol"]),
        "reviewer": _proof(gold_key, protocol["signing_message"]),
    }
    specialist_args = [
        "--holdout-custody",
        str(custody),
        "--holdout-development-suite",
        dev,
        "--holdout-release",
        _write(custody / "release.json", evidence["holdout_release"]),
        "--suite",
        _write(custody / "suite.json", asdict(suite)),
        "--models",
        models,
        "--gold-trust",
        trust,
        "--candidate-package",
        _write(custody / "package.json", package),
        "--gold-review",
        _write(custody / "gold-review.json", evidence["gold_review"]),
        "--gold-authentication",
        _write(custody / "gold-auth.json", evidence["gold_authentication"]),
        "--deployment-qualification-policy",
        policy_arg,
    ]
    measured = ["--variants", "generic", "--measure-ollama-process-memory"]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "BenchmarkTransport", _FixtureTransport)
        if os.name != "posix" or os.geteuid() == 0:
            # The same test uses the actual filesystem gate on a non-root POSIX host.
            patch.setattr(
                "potbot.evaluation.agentic_holdout.verify_holdout_custody",
                lambda *_args, **_kwargs: None,
            )
        specialist_plan = custody / "specialist-plan.json"
        assert (
            cli.main(
                [
                    "prepare-experiment",
                    *specialist_args,
                    *measured,
                    "--output",
                    str(specialist_plan),
                ]
            )
            == 0
        )
        specialist_run = UUID(int=1)
        dispatch = ["--confirm-prompt-disclosure", "--store-text", "--output-dir", str(custody)]
        assert (
            cli.main(
                [
                    "run",
                    *specialist_args,
                    "--variants",
                    "generic",
                    "--experiment-plan",
                    str(specialist_plan),
                    *dispatch,
                ],
                planned_run_id=specialist_run,
            )
            == 0
        )
        specialist_report = custody / str(specialist_run) / "report.json"
        pair_dir = custody / "paired"
        build = [
            "build-review-suite",
            "--suite",
            specialist_args[specialist_args.index("--suite") + 1],
            "--models",
            models,
            "--results",
            str(specialist_report),
            "--first",
            "baseline",
            "--second",
            "candidate",
            "--variants",
            "generic",
            "--output-dir",
            str(pair_dir),
        ]
        with pytest.raises(SystemExit, match="2"):
            cli.main(build)
        assert cli.main([*build, "--holdout-custody", str(custody)]) == 0

        bundle = pair_dir / "review-bundle.json"
        reviewer_models = _write(
            custody / "reviewer-models.json",
            {"schema_version": 1, "models": [asdict(m) for m in reviewers]},
        )
        review_args = [
            "--suite",
            str(pair_dir / "review-suite.json"),
            "--models",
            reviewer_models,
            "--review-bundle",
            str(bundle),
            "--shuffle-seed",
            "11",
        ]
        review_plan = custody / "reviewer-plan.json"
        prepare_review = [
            "prepare-experiment",
            *review_args,
            *measured,
            "--output",
            str(review_plan),
        ]
        with pytest.raises(SystemExit, match="2"):
            cli.main(prepare_review)
        assert cli.main([*prepare_review, "--holdout-custody", str(custody)]) == 0
        review_run = UUID(int=2)
        assert (
            cli.main(
                [
                    "run",
                    *review_args,
                    "--holdout-custody",
                    str(custody),
                    "--variants",
                    "generic",
                    "--experiment-plan",
                    str(review_plan),
                    *dispatch,
                ],
                planned_run_id=review_run,
            )
            == 0
        )
        review_report = custody / str(review_run) / "report.json"

        def forbidden(*_args, **_kwargs):
            pytest.fail("The offline assessment attempted generation")

        patch.setattr(cli, "BenchmarkTransport", forbidden)
        audit_args = [
            "audit-experiment",
            *specialist_args,
            "--experiment-plan",
            str(specialist_plan),
            "--results",
            str(specialist_report),
            "--qualification-reviewer-plan",
            str(review_plan),
            "--qualification-reviewer-results",
            str(review_report),
            "--qualification-reviewer-models",
            reviewer_models,
            "--qualification-reviewer-bundle",
            str(bundle),
        ]
        held = custody / "assessment-held.json"
        assert cli.main([*audit_args, "--output", str(held)]) == 2
        assert not (custody / "partial-audit.json").exists()
        with pytest.raises(SystemExit, match="2"):
            cli.main([*audit_args[:-2], "--output", str(custody / "partial-audit.json")])
        assert not (custody / "partial-audit.json").exists()
        assessment = _read(held)["deployment_qualification"]
        assert assessment["blockers"] == ["device_observations_missing"]
        request = assessment["device_observation_request"]
        statement = {
            "schema": "potbot.qualification-device-observations/1",
            "study_sha256": request["study_sha256"],
            "device_scope_sha256": request["device_scope_sha256"],
            "runtime_sha256": request["runtime_sha256"],
            "captures": {
                phase: {
                    **window,
                    "ram": {"basis": "kernel_high_water", "peak_bytes": 1024**3},
                    "vram": {"basis": "device_high_water", "peak_bytes": 0},
                }
                for phase, window in request["run_windows"].items()
            },
        }
        device = _write(custody / "device.json", _signed(statement, observer))
        verified = custody / "assessment-verified.json"
        assert (
            cli.main([*audit_args, "--device-observations", device, "--output", str(verified)]) == 0
        )

    return (
        _read(specialist_plan),
        _read(specialist_report),
        suite,
        specialist,
        evidence,
        ReviewerStudy(_read(review_plan), _read(review_report), _read(bundle), reviewers),
        statement,
        observer,
        _read(verified),
    )


def _signed(statement: dict, signer: Ed25519PrivateKey) -> dict:
    return {**statement, "observer": _proof(signer, device_measurement_signing_message(statement))}


def test_signed_study_regrades_specialist_and_both_reviewer_orders(study):
    _, _, suite, _, _, _, _, _, audit = study
    result = audit["deployment_qualification"]
    assert result["evidence_ready_for_operator_review"] is True
    assert result["blockers"] == []
    assert audit["qualified"] is result["promotion_ready"] is False
    assert audit["automatic_routing_changes"] == result["model_requests"] == 0
    assert result["specialist"]["paired_comparison"]["paired_objective_cases"] == 12
    assert result["reviewer"]["calibration"]["symmetric_correct_source_tasks"] == 12
    assert result["reviewer"]["calibration"]["observed_valid_verdicts"] == 24
    assert result["reviewer"]["runner_coverage"][0]["attempts_with_process_memory"] == 24
    retained = canonical_json(result)
    assert suite.cases[0].task not in retained
    assert "Candidate A:" not in retained


@pytest.mark.parametrize(
    ("basis", "peak", "blocker"),
    [
        ("sampled_maximum", 1024, "specialist_ram_high_water_unavailable"),
        ("unavailable", None, "specialist_ram_high_water_unavailable"),
        ("kernel_high_water", 5 * 1024**3, "specialist_ram_peak_limit"),
    ],
)
def test_missing_sampled_and_over_limit_peaks_stay_held(study, basis, peak, blocker):
    plan, report, suite, models, evidence, reviewer, statement, observer, _ = study
    altered = deepcopy(statement)
    altered["captures"]["specialist"]["ram"] = {"basis": basis, "peak_bytes": peak}
    result = audit_deployment_qualification(
        plan,
        report,
        suite,
        models,
        evidence=evidence,
        reviewer=reviewer,
        device_observations=_signed(altered, observer),
    )["deployment_qualification"]
    assert result["evidence_ready_for_operator_review"] is False
    assert blocker in result["blockers"]


def test_device_capture_must_cover_separate_run_windows(study):
    plan, report, suite, models, evidence, reviewer, statement, observer, _ = study
    altered = deepcopy(statement)
    altered["captures"]["specialist"]["finished_at"] = altered["captures"]["reviewer"][
        "finished_at"
    ]
    result = audit_deployment_qualification(
        plan,
        report,
        suite,
        models,
        evidence=evidence,
        reviewer=reviewer,
        device_observations=_signed(altered, observer),
    )["deployment_qualification"]
    assert result["blockers"] == ["device_capture_windows_overlap"]


@pytest.mark.parametrize(
    "which", ["policy", "signature", "study", "source_report", "reviewer_plan"]
)
def test_substituted_evidence_is_refused(study, which):
    plan, report, suite, models, evidence, reviewer, statement, observer, _ = study
    altered = deepcopy(statement)
    if which == "policy":
        evidence = deepcopy(evidence)
        evidence[POLICY_KEY]["specialist"]["minimum_accuracy_lower_95_bps"] += 1
    elif which == "signature":
        observer = Ed25519PrivateKey.generate()
    elif which == "study":
        altered["study_sha256"] = "0" * 64
    elif which == "source_report":
        report = {**report, "run_id": str(UUID(int=99))}
    else:
        reviewer = replace(reviewer, plan={**reviewer.plan, "shuffle_seed": 99})
    with pytest.raises(InvalidInputError):
        audit_deployment_qualification(
            plan,
            report,
            suite,
            models,
            evidence=evidence,
            reviewer=reviewer,
            device_observations=_signed(altered, observer),
        )
