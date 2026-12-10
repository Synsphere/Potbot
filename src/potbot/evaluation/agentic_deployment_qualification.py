"""Regrade a protected specialist and independent reviewer study with device evidence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_atomic_bench import compare_atomic
from potbot.evaluation.agentic_experiments import _EVIDENCE, audit_atomic_experiment
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_model_bench import ModelTarget, RoleSuite, _wilson_lower
from potbot.evaluation.agentic_ollama_process import PROCESS_PROFILE_KEY
from potbot.evaluation.agentic_qualification_policy import (
    POLICY_KEY,
    fields,
    integer,
    qualification_policy,
    require,
)
from potbot.evaluation.agentic_reviewers import (
    build_reviewer_bundle,
    calibrate_reviewers,
    reviewer_suite,
)
from potbot.evaluation.checked_synthesis_bench import SIGNED_FACT_CONTROLS
from potbot.evaluation.paired_confidence import HOEFFDING_95

_DEVICE_SCHEMA = "potbot.qualification-device-observations/1"
_DEVICE_FIELDS = {"schema", "study_sha256", "device_scope_sha256", "runtime_sha256", "captures"}
_MAX_BYTES = 2**53 - 1


@dataclass(frozen=True, slots=True)
class ReviewerStudy:
    plan: dict[str, Any]
    report: dict[str, Any]
    bundle: dict[str, Any]
    models: list[ModelTarget]


def device_measurement_signing_message(statement: object) -> str:
    """Exact UTF-8 device statement to sign with the independently pinned key."""
    payload = fields(statement, _DEVICE_FIELDS, "device observation statement")
    return f"Potbot qualification device observations v1\n{canonical_json(payload)}\n"


def _utc(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise InvalidInputError("Device coverage needs an explicit UTC timestamp")
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        raise InvalidInputError("Invalid device coverage timestamp") from None
    if timestamp.tzinfo is None or timestamp.utcoffset() != timedelta(0) or "T" not in value:
        raise InvalidInputError("Device coverage timestamp must use UTC")
    return timestamp.astimezone(UTC)


def _interval(value: dict[str, Any]) -> tuple[datetime, datetime]:
    start, end = _utc(value["started_at"]), _utc(value["finished_at"])
    require(timedelta(0) < end - start <= timedelta(days=7), "Invalid device coverage interval")
    return start, end


def _window(report: dict[str, Any]) -> dict[str, str] | None:
    if "execution_window" not in report:
        return None
    window = fields(report["execution_window"], {"started_at", "finished_at"}, "execution window")
    _interval(window)
    require(
        window["finished_at"] == report.get("created_at"),
        "Execution window differs from the report",
    )
    return window


def _peak(value: object, metric: str, maximum: int, blockers: list[str], phase: str) -> None:
    peak = fields(value, {"basis", "peak_bytes"}, "device peak")
    basis = peak["basis"]
    supported = (
        ("kernel_high_water", "sampled_maximum", "unavailable")
        if metric == "ram"
        else ("device_high_water", "sampled_maximum", "unavailable")
    )
    number = peak["peak_bytes"]
    require(
        basis in supported
        and (
            number is None
            if basis == "unavailable"
            else integer(number, int(metric == "ram"), _MAX_BYTES)
        ),
        "Invalid device peak basis or byte count",
    )
    if basis in ("sampled_maximum", "unavailable"):
        blockers.append(f"{phase}_{metric}_high_water_unavailable")
    if number is not None and number > maximum:
        blockers.append(f"{phase}_{metric}_peak_limit")


def _device_checks(
    observation: object,
    request: dict[str, Any] | None,
    limits: dict[str, Any],
    blockers: list[str],
) -> dict[str, Any] | None:
    if observation is None:
        blockers.append("device_observations_missing")
        return None
    require(request is not None, "Device observations need both retained run windows")
    assert request is not None
    signed = fields(observation, _DEVICE_FIELDS | {"observer"}, "signed device observations")
    statement = {key: signed[key] for key in _DEVICE_FIELDS}
    require(
        statement["schema"] == _DEVICE_SCHEMA
        and statement["study_sha256"] == request["study_sha256"]
        and statement["device_scope_sha256"] == limits["scope_sha256"]
        and statement["runtime_sha256"] == limits["runtime_sha256"],
        "Device observations differ from the signed study scope or runtime",
    )
    _verify(
        signed["observer"],
        limits["observer_signer_sha256"],
        device_measurement_signing_message(statement),
        "device observer",
    )
    captures = fields(statement["captures"], {"specialist", "reviewer"}, "device captures")
    intervals = {}
    for phase in ("specialist", "reviewer"):
        capture = fields(
            captures[phase], {"started_at", "finished_at", "ram", "vram"}, "device capture"
        )
        start, end = _interval(capture)
        run_start, run_end = _interval(request["run_windows"][phase])
        if start > run_start or end < run_end:
            blockers.append(f"{phase}_device_capture_incomplete")
        intervals[phase] = (start, end)
        _peak(capture["ram"], "ram", limits["maximum_ram_bytes"], blockers, phase)
        _peak(capture["vram"], "vram", limits["maximum_vram_bytes"], blockers, phase)
    if intervals["specialist"][1] > intervals["reviewer"][0]:
        blockers.append("device_capture_windows_overlap")
    return {
        "observation_sha256": content_hash(signed),
        "observer_signer_sha256": limits["observer_signer_sha256"],
        "captures": captures,
    }


def _runner_coverage(
    report: dict[str, Any],
    plan: dict[str, Any],
    native: list[ModelTarget],
    blockers: list[str],
    phase: str,
) -> list[dict[str, Any]]:
    """Use the already regraded native process rows, with planned denominators."""
    rows = report["results"]
    coverage = []
    for target in native:
        scheduled = sum(cell["model_id"] == target.id for cell in plan["cells"])
        samples = [
            receipt
            for row in rows
            if row["model_id"] == target.id
            if (receipt := (row.get("ollama_deployment") or {}).get("process_memory")) is not None
        ]
        layers = sorted({sample["model_layer_sha256"] for sample in samples})
        if not scheduled or len(samples) != scheduled or len(layers) != 1:
            blockers.append(f"{phase}_runner_evidence_incomplete")
        coverage.append(
            {
                "model_id": target.id,
                "model_revision": target.revision,
                "planned_attempts": scheduled,
                "attempts_with_process_memory": len(samples),
                "model_layer_sha256": layers[0] if len(layers) == 1 else None,
            }
        )
    return coverage


def _specialist_checks(
    policy: dict[str, Any],
    plan: dict[str, Any],
    report: dict[str, Any],
    audit: dict[str, Any],
    suite: RoleSuite,
    models: list[ModelTarget],
    blockers: list[str],
) -> dict[str, Any]:
    limits = policy["specialist"]
    comparison = compare_atomic(
        report,
        suite,
        models,
        baseline=limits["baseline"],
        candidate=limits["candidate"],
        variants=(limits["variant"],),
        repeat=plan["repeat"],
        minimum_cases=limits["minimum_cases"],
        paired_confidence_method=limits.get("paired_confidence_method", HOEFFDING_95),
    )
    (paired,) = comparison["comparisons"]
    candidate = next(row for row in audit["cohorts"] if row["model_id"] == limits["candidate"])
    lower = _wilson_lower(candidate["all_repeats_passed_cases"], candidate["distinct_cases"])
    if not audit["complete_for_analysis"] or not paired["comparison_ready"]:
        blockers.append("specialist_paired_evidence_incomplete")
    if lower * 10000 < limits["minimum_accuracy_lower_95_bps"]:
        blockers.append("specialist_correctness_floor")
    interval = paired["paired_interval_95"]
    if interval is None or interval[0] * 10000 < -limits["maximum_accuracy_drop_bps"]:
        blockers.append("specialist_paired_quality_margin")
    return {"paired_comparison": paired, "accuracy_lower_95": lower}


def _reviewer_checks(
    policy: dict[str, Any],
    specialist_plan: dict[str, Any],
    specialist_report: dict[str, Any],
    specialist_suite: RoleSuite,
    specialist_models: list[ModelTarget],
    study: ReviewerStudy,
    blockers: list[str],
    *,
    evidence: dict[str, Any],
) -> dict[str, Any]:
    limits = policy["reviewer"]
    specialist = policy["specialist"]
    require(
        isinstance(study.plan, dict)
        and len(study.models) == 1
        and study.models[0].backend == "loopback_ollama_v1"
        and study.models[0].roles == ("judge",)
        and content_hash([asdict(model) for model in study.models]) == limits["targets_sha256"]
        and study.plan.get("variants") == [limits["variant"]]
        and study.plan.get("repeat") == limits["repeat"]
        and study.plan.get("shuffle_seed") == limits["shuffle_seed"]
        and study.plan.get("execution_order", "shuffled") == limits["execution_order"]
        and PROCESS_PROFILE_KEY in study.plan,
        "Reviewer study differs from the released deployment design",
    )
    expected_bundle = build_reviewer_bundle(
        specialist_report,
        specialist_suite,
        specialist_models,
        first=specialist["baseline"],
        second=specialist["candidate"],
        variants=(specialist["variant"],),
        repeat=specialist_plan["repeat"],
        source_variant=specialist["variant"],
        fact_control_package=(
            evidence.get("candidate_package")
            if limits.get("pair_source") == SIGNED_FACT_CONTROLS
            else None
        ),
    )
    require(
        canonical_json(study.bundle) == canonical_json(expected_bundle),
        "Reviewer bundle differs from the frozen specialist study and its declared pair source",
    )
    suite, _, _ = reviewer_suite(study.bundle)
    reviewer_audit = audit_atomic_experiment(
        study.plan,
        study.report,
        suite,
        study.models,
        evidence={**dict.fromkeys(_EVIDENCE), "review_bundle": study.bundle},
    )
    calibration = calibrate_reviewers(
        study.bundle,
        study.report,
        study.models,
        variants=(limits["variant"],),
        repeat=limits["repeat"],
        minimum_pairs=limits["minimum_pairs"],
    )
    (row,) = calibration["reviewers"]
    if not reviewer_audit["complete_for_analysis"] or not row["comparison_ready"]:
        blockers.append("reviewer_calibration_incomplete")
    lower = row["wilson_lower_95"]
    if lower is None or lower * 10000 < limits["minimum_accuracy_lower_95_bps"]:
        blockers.append("reviewer_correctness_floor")
    approvals, verdicts = row["observed_wrong_answer_approvals"], row["observed_valid_verdicts"]
    if not verdicts or approvals * 10000 > limits["maximum_wrong_approvals_bps"] * verdicts:
        blockers.append("reviewer_wrong_approval_limit")
    return {
        "audit": reviewer_audit,
        "calibration": row,
        **({"pair_source": limits["pair_source"]} if "pair_source" in limits else {}),
    }


def audit_deployment_qualification(
    plan: dict[str, Any],
    report: dict[str, Any],
    suite: RoleSuite,
    models: list[ModelTarget],
    *,
    evidence: dict[str, Any],
    reviewer: ReviewerStudy | None = None,
    device_observations: object = None,
) -> dict[str, Any]:
    """Evaluate retained evidence. A successful study does not grant routing authority."""
    policy = qualification_policy(evidence.get(POLICY_KEY))
    audit = audit_atomic_experiment(plan, report, suite, models, evidence=evidence)
    holdout = audit.get("protected_holdout")
    require(
        isinstance(holdout, dict)
        and holdout.get("qualification_policy_sha256") == content_hash(policy)
        and PROCESS_PROFILE_KEY in plan,
        "Qualification needs a signed protected holdout with a frozen process profile",
    )
    assert isinstance(holdout, dict)
    blockers: list[str] = []
    specialist = _specialist_checks(policy, plan, report, audit, suite, models, blockers)
    specialist["runner_coverage"] = _runner_coverage(
        report,
        plan,
        [model for model in models if model.backend == "loopback_ollama_v1"],
        blockers,
        "specialist",
    )
    review = None
    request = None
    if reviewer is None:
        blockers.append("reviewer_study_missing")
    else:
        review = _reviewer_checks(
            policy, plan, report, suite, models, reviewer, blockers, evidence=evidence
        )
        review["runner_coverage"] = _runner_coverage(
            reviewer.report, reviewer.plan, reviewer.models, blockers, "reviewer"
        )
        source_window, reviewer_window = _window(report), _window(reviewer.report)
        if source_window is None or reviewer_window is None:
            blockers.append("execution_windows_missing")
        elif _interval(source_window)[1] > _interval(reviewer_window)[0]:
            blockers.append("reviewer_execution_order")
        else:
            windows = {"specialist": source_window, "reviewer": reviewer_window}
            study = {
                "holdout_protocol_sha256": holdout["protocol_sha256"],
                "qualification_policy_sha256": content_hash(policy),
                "specialist_plan_sha256": audit["plan_sha256"],
                "specialist_report_sha256": audit["report_sha256"],
                "reviewer_plan_sha256": review["audit"]["plan_sha256"],
                "reviewer_report_sha256": review["audit"]["report_sha256"],
                "run_windows": windows,
            }
            request = {
                "study_sha256": content_hash(study),
                "run_windows": windows,
                "device_scope_sha256": policy["device"]["scope_sha256"],
                "runtime_sha256": policy["device"]["runtime_sha256"],
            }
    device = _device_checks(device_observations, request, policy["device"], blockers)
    return {
        **audit,
        "deployment_qualification": {
            "schema": "potbot.protected-deployment-assessment/1",
            "qualification_policy_sha256": content_hash(policy),
            "specialist": specialist,
            "reviewer": review,
            "device_observation_request": request,
            "device_observations": device,
            "blockers": sorted(set(blockers)),
            "evidence_ready_for_operator_review": not blockers,
            "promotion_ready": False,
            "model_requests": 0,
        },
    }
