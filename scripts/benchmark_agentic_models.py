#!/usr/bin/env python3
"""Opt-in agentic role/prompt matrix benchmark (no downloads or paid calls by default).

Prepare:   python scripts/benchmark_agentic_models.py prepare-public-workflow-suite --output ...
Preflight: python scripts/benchmark_agentic_models.py preflight --suite ... --models ...
Run:       python scripts/benchmark_agentic_models.py run --suite ... --models ... --output-dir ...
Monitor:   python scripts/benchmark_agentic_models.py monitor --history-dir ... --output ...
"""

from __future__ import annotations

import argparse
import html
import json
import os
import random
import sys
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from potbot.domain.errors import InvalidInputError, SchemaViolationError, ScopeDeniedError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import (
    ModelTarget,
    Observation,
    RoleSuite,
    judge_agreement,
    judge_case,
    monitor_history,
    observe_case,
    prompt_for_case,
    summarise,
)
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.agentic_monitor import HealthEvent, review_health_events
from potbot.evaluation.agentic_ollama_process import PROCESS_PROFILE_KEY
from potbot.evaluation.agentic_qualification_policy import POLICY_KEY
from potbot.evaluation.agentic_qwen import QWEN_ATOMIC_VARIANT
from potbot.evaluation.agentic_reviewers import PROTECTED_REVIEW_KEY
from potbot.evaluation.checked_synthesis_bench import (
    BENCHMARK_VARIANTS,
    CHECKED_ARMS,
    QWEN_NATIVE_WORKFLOW_ARMS,
    BenchmarkVariant,
    check_matrix,
)
from potbot.models.hosted_policy import HostedPolicy
from potbot.service_credentials import ServiceCredentials

_QUALIFICATION_REVIEWER_FILES = (
    "qualification_reviewer_plan",
    "qualification_reviewer_results",
    "qualification_reviewer_models",
    "qualification_reviewer_bundle",
)


def _read(path: Path, *, limit: int = 1024 * 1024) -> Any:
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise InvalidInputError("benchmark input exceeds the size limit")
    return json.loads(raw.decode("utf-8"))


def _strict_read(path: Path, *, limit: int = 8 * 1024 * 1024) -> Any:
    from potbot.models.envelopes import strict_json

    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    return strict_json(raw, max_output_bytes=limit)


def _targets(path: Path) -> list[ModelTarget]:
    document = _read(path)
    if (
        not isinstance(document, dict)
        or set(document) != {"schema_version", "models"}
        or document["schema_version"] != 1
        or not isinstance(document["models"], list)
    ):
        raise InvalidInputError("invalid model target document")
    targets = [ModelTarget.from_dict(x) for x in document["models"]]
    if not 1 <= len(targets) <= 16 or len({m.id for m in targets}) != len(targets):
        raise InvalidInputError("model targets must be distinct and bounded")
    return targets


def _ollama_deployment_html(summary: dict[str, Any] | None, measure_process: bool) -> str:
    if summary is None:
        return ""
    fields = (
        ("loaded_model_size_bytes", 1024**2),
        ("loaded_model_vram_bytes", 1024**2),
        ("loaded_context_tokens", 1),
        ("load_duration_ns", 10**6),
        ("total_duration_ns", 10**6),
    )
    rows = []
    for cohort in summary["cohorts"]:
        attempts = cohort["retained_attempts"]
        stats = cohort["statistics"]
        metrics = []
        for field, divisor in fields:
            measure = stats["metrics"][field] if stats is not None else None
            metrics.append(
                "Unknown"
                if measure is None or measure["median"] is None
                else f"{measure['median'] / divisor:,.2f} ({measure['reported']}/{attempts})"
            )
        if measure_process:
            readings = stats.get("process_memory", []) if stats is not None else []
            metrics.append(
                " / ".join(
                    f"{sample['maximum_observed_peak_rss_bytes'] / (1024**2):,.2f} "
                    f"({sample['reported']}/{attempts}, {sample['method']})"
                    for sample in readings
                )
                or "Unknown"
            )
        cells = [cohort[key] for key in ("model_id", "role", "split", "variant")] + metrics
        rows.append("<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>")
    process_column = "<th>Runner lifetime peak MiB</th>" if measure_process else ""
    process_hint = (
        "<p>Runner memory shows the largest reported process lifetime peak for each OS method.</p>"
        if measure_process
        else ""
    )
    return (
        "<h2>Ollama deployment measurements</h2>"
        "<p>Server-reported samples after generation. Each median shows its sample coverage. "
        "Device-wide memory peaks remain unknown.</p>"
        f"{process_hint}<table><tr><th>Model</th><th>Role</th><th>Split</th><th>Prompt</th>"
        "<th>Model MiB</th><th>VRAM MiB</th><th>Context tokens</th>"
        f"<th>Load ms</th><th>Server ms</th>{process_column}</tr>" + "".join(rows) + "</table>"
    )


def _report_html(document: dict[str, Any]) -> str:
    rows = document["summary"]["rows"]
    header = "<tr><th>Role</th><th>Model</th><th>Prompt</th><th>Completed</th><th>Pass</th><th>Wilson lower 95%</th><th>Median ms</th><th>Measured billed µunits</th></tr>"
    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{html.escape(str(cell))}</td>"
            for cell in (
                r["role"],
                r["model_id"],
                r["variant"],
                f"{r['completed']}/{r['total']}",
                r["accuracy"],
                r["wilson_lower_95"],
                r["median_latency_ms"],
                r["measured_billed_microunits"],
            )
        )
        + "</tr>"
        for r in rows
    )
    detail = "".join(
        "<tr>"
        + "".join(
            f"<td>{html.escape(str(cell))}</td>"
            for cell in (
                r["case_id"],
                r["role"],
                r["model_id"],
                r["variant"],
                r["input_profile"],
                r["trial"],
                r["status"],
                r["returned_model"],
                r["model_identity"],
                r["score"],
                r["elapsed_ms"],
                (
                    r["response"]
                    if r["response"] is not None
                    else "[output hash only: " + str(r["output_sha256"]) + "]"
                ),
            )
        )
        + "</tr>"
        for r in sorted(
            document["results"],
            key=lambda v: (v["case_id"], v["variant"], v["trial"], v["model_id"]),
        )
    )
    return (
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<title>Potbot model-role benchmark</title>"
        "<style>body{font:15px system-ui;max-width:1300px;margin:3em auto;padding:0 1em}"
        "table{border-collapse:collapse;width:100%}td,th{border:1px solid #bbb;padding:.5em;text-align:left}"
        "th{background:#eee}small{color:#555}</style>"
        "<h1>Potbot model-role comparison</h1>"
        "<p>Objective fixture/rubric matches, not verified end-to-end task execution. "
        "Scores and routing recommendations are <strong>advisory only</strong>.</p>"
        f"<p>Run {html.escape(document['run_id'])}; suite {html.escape(document['suite_sha256'])}</p>"
        f"<p>Execution: {html.escape(document['execution']['status'])}. Returned labels are unauthenticated declarations.</p>"
        f"<table>{header}{body}</table>"
        f"{_ollama_deployment_html(document['summary'].get('ollama_deployment'), PROCESS_PROFILE_KEY in document)}"
        "<h2>Side-by-side attempts (same suite tasks and input hashes)</h2>"
        "<table><tr><th>Case</th><th>Role</th><th>Model</th><th>Prompt profile</th>"
        "<th>Input profile</th><th>Trial</th><th>Status</th><th>Returned model label</th>"
        "<th>Label comparison</th><th>Rubric match</th><th>Latency ms</th><th>Output</th></tr>"
        f"{detail}</table>"
        "<h2>Paired input-profile comparisons</h2>"
        f"<pre>{html.escape(json.dumps(document['summary']['input_comparisons'], indent=2))}</pre>"
        "<h2>Judge calibration</h2>"
        f"<pre>{html.escape(json.dumps(document['judges'], indent=2))}</pre>"
        "<small>Unknown tokens/billing are displayed as unknown, not as zero.</small></html>"
    )


def _private_write(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation; benchmark receipts are never silently overwritten.
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(contents)


def _preflight(
    models: list[ModelTarget], suite: RoleSuite, variants: list[BenchmarkVariant], repeat: int
) -> dict[str, Any]:
    check_matrix(suite, models, variants)
    matrix = [
        (case.id, case.role, model.id, variant, trial)
        for case in suite.cases
        for model in models
        if case.role in model.roles
        for variant in variants
        for trial in range(1, repeat + 1)
    ]
    paid = sum(
        1
        for _, _, mid, _, _ in matrix
        if next(m for m in models if m.id == mid).backend == "hosted"
    )
    local = sum(
        1
        for _, _, mid, _, _ in matrix
        if next(m for m in models if m.id == mid).backend
        in {"loopback_openai", "loopback_ollama_v1"}
    )
    return {
        "suite_sha256": suite.identity,
        "model_targets_sha256": content_hash([asdict(model) for model in models]),
        "matrix_attempts": len(matrix),
        "possible_hosted_calls": paid,
        "possible_local_calls": local,
        "deterministic_attempts": len(matrix) - paid - local,
        "network_started": False,
        "qualified": False,
    }


def _parsed_variants(raw: str) -> list[BenchmarkVariant]:
    variants = raw.split(",")
    if (
        not variants
        or any(v not in BENCHMARK_VARIANTS for v in variants)
        or len(set(variants)) != len(variants)
    ):
        raise InvalidInputError("Choose distinct supported benchmark prompt variants")
    return variants  # type: ignore[return-value]


def _review_bundle(args: argparse.Namespace) -> dict[str, Any] | None:
    path = getattr(args, "review_bundle", None)
    if path is None:
        return None
    from potbot.evaluation.agentic_experiments import read_experiment_document

    bundle = read_experiment_document(path)
    if not isinstance(bundle, dict):
        raise InvalidInputError("Invalid reviewer bundle")
    if PROTECTED_REVIEW_KEY in bundle and getattr(args, "holdout_custody", None) is None:
        raise InvalidInputError("Protected reviewer inputs require evaluator custody")
    return bundle


def _review_admission(
    args: argparse.Namespace, suite: RoleSuite, models: list[ModelTarget]
) -> str | None:
    marked = suite.id.startswith("atomic-review-") or any(
        "review_pair_sha256" in (case.context or {}) for case in suite.cases
    )
    bundle = _review_bundle(args)
    if bundle is None:
        if marked:
            raise InvalidInputError("frozen reviewer tasks require their exact provenance bundle")
        return None
    from potbot.evaluation.agentic_reviewers import admit_reviewer_models, reviewer_suite

    if PROTECTED_REVIEW_KEY in bundle and (
        getattr(args, "experiment_plan", None) is None
        or any(model.backend == "hosted" for model in models)
    ):
        raise InvalidInputError("Protected review requires a frozen local benchmark")
    frozen, _, subjects = reviewer_suite(bundle)
    if frozen != suite:
        raise InvalidInputError("reviewer suite differs from its frozen bundle")
    admit_reviewer_models(models, subjects)
    return str(bundle["bundle_sha256"])


def _gold_evidence(args: argparse.Namespace) -> dict[str, Any]:
    paths = {name: getattr(args, name, None) for name in ("gold_trust", "gold_authentication")}
    if bool(paths["gold_trust"]) != bool(paths["gold_authentication"]):
        raise InvalidInputError("Gold authentication requires a separately pinned trust policy")
    return {name: _strict_read(path, limit=64 * 1024) for name, path in paths.items() if path}


def _candidate_admission(
    args: argparse.Namespace, suite: RoleSuite, experiment: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    path = getattr(args, "candidate_package", None)
    review_path = getattr(args, "gold_review", None)
    gold_evidence = _gold_evidence(args)
    if path is None:
        if review_path is not None or gold_evidence:
            raise InvalidInputError("gold review requires its exact candidate package")
        return None
    if getattr(args, "dataset_card", None) is not None:
        raise InvalidInputError("public fixture cards and private candidates are separate inputs")
    from potbot.evaluation.agentic_candidate_dataset import (
        audit_candidate_review,
        candidate_package,
    )

    document = _strict_read(path)
    frozen, package = candidate_package(document)
    if frozen != suite:
        raise InvalidInputError("candidate suite differs from its frozen package")
    review = _strict_read(review_path) if review_path else None
    if not gold_evidence:
        if experiment is not None and "gold_authentication" in experiment["evidence_sha256"]:
            raise InvalidInputError("Frozen gold authentication is missing at execution admission")
        return audit_candidate_review(package, review)

    from potbot.evaluation.agentic_gold_authentication import authenticated_experiment_review

    report = authenticated_experiment_review(
        suite, {**gold_evidence, "candidate_package": package, "gold_review": review}
    )
    assert report is not None
    verified = report["authentication"]
    if experiment is None or (
        experiment["evidence_sha256"].get("gold_trust") != verified["trust_sha256"]
        or experiment["evidence_sha256"].get("gold_authentication")
        != verified["authentication_sha256"]
        or experiment["evidence_sha256"].get("gold_review") != report["review_sha256"]
    ):
        raise InvalidInputError("Authenticated gold requires its exact frozen experiment evidence")
    return report


def _deployment_admission(
    args: argparse.Namespace, suite: RoleSuite, models: list[ModelTarget]
) -> dict[str, Any]:
    bindings = getattr(args, "deployment_bindings", None)
    root = getattr(args, "project_root", None)
    if (bindings is None) != (root is None):
        raise InvalidInputError("deployment bindings and owning project root are required together")
    if bindings is None:
        return {
            "status": "unbound",
            "qualified": False,
            "server_loaded_identity_authenticated": False,
        }
    assert root is not None
    from potbot.evaluation.agentic_deployments import inspect_benchmark_deployments
    from potbot.models.envelopes import strict_json

    with bindings.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    document = strict_json(raw, max_output_bytes=1024 * 1024)
    return inspect_benchmark_deployments(document, models, suite, project_root=root)


def _add_holdout_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--holdout-custody", type=Path)
    parser.add_argument("--holdout-development-suite", type=Path)
    parser.add_argument("--holdout-release", type=Path)
    parser.add_argument("--deployment-qualification-policy", type=Path)


def _check_holdout_paths(args: argparse.Namespace) -> None:
    custody = args.holdout_custody
    specialist = args.holdout_development_suite is not None or args.holdout_release is not None
    if not specialist and custody is None:
        if args.deployment_qualification_policy is not None:
            raise InvalidInputError("Deployment qualification requires protected holdout custody")
        return
    inputs = [args.suite]
    if specialist:
        specialists = (
            custody,
            args.holdout_development_suite,
            args.holdout_release,
            args.candidate_package,
            args.gold_review,
            args.gold_trust,
            args.gold_authentication,
        )
        if not all(specialists):
            raise InvalidInputError(
                "Protected holdout custody, release, development and gold are required"
            )
        inputs.extend(
            (
                args.candidate_package,
                args.gold_review,
                args.gold_authentication,
                args.holdout_release,
            )
        )
    elif (
        getattr(args, "review_bundle", None) is None
        or args.deployment_qualification_policy is not None
    ):
        raise InvalidInputError("Protected evaluator custody needs the exact reviewer bundle")

    from potbot.evaluation.agentic_holdout import verify_holdout_custody

    inputs.extend(
        path
        for name in (
            "experiment_plan",
            "results",
            "review_bundle",
            "deployment_qualification_policy",
            "device_observations",
            *_QUALIFICATION_REVIEWER_FILES,
        )
        if (path := getattr(args, name, None)) is not None
    )
    outputs: list[Path] = []
    if args.command == "run":
        outputs.append(args.output_dir)
    elif getattr(args, "output", None) is not None:
        outputs.append(args.output.parent)
    verify_holdout_custody(args.holdout_custody, inputs=inputs, output_directories=outputs)


def _experiment_evidence(args: argparse.Namespace) -> dict[str, Any]:
    evidence = {
        name: _strict_read(getattr(args, name)) if getattr(args, name, None) else None
        for name in (
            "candidate_package",
            "gold_review",
            "dataset_card",
            "deployment_bindings",
        )
    }
    evidence["review_bundle"] = _review_bundle(args)
    qualification = getattr(args, "deployment_qualification_policy", None)
    if qualification is not None:
        evidence[POLICY_KEY] = _strict_read(qualification, limit=64 * 1024)
    for name in ("shadow_policy", "holdout_development_suite", "holdout_release"):
        if (path := getattr(args, name, None)) is not None:
            evidence[name] = _strict_read(path)
    evidence.update(_gold_evidence(args))
    return evidence


def _experiment_admission(
    args: argparse.Namespace,
    suite: RoleSuite,
    models: list[ModelTarget],
    variants: list[BenchmarkVariant],
) -> dict[str, Any] | None:
    path = getattr(args, "experiment_plan", None)
    if path is None:
        if set(variants).intersection(CHECKED_ARMS) and getattr(args, "command", "run") == "run":
            raise InvalidInputError(
                "Checked comparisons require their exact frozen experiment plan"
            )
        qwen_arms = (QWEN_ATOMIC_VARIANT, *QWEN_NATIVE_WORKFLOW_ARMS)
        if set(qwen_arms).intersection(variants) and getattr(args, "command", "run") == "run":
            raise InvalidInputError("Qwen comparisons require their exact frozen experiment plan")
        if getattr(args, "shadow_policy", None) is not None:
            raise InvalidInputError("shadow criteria require their frozen experiment plan")
        if getattr(args, "holdout_release", None) is not None:
            raise InvalidInputError(
                "Protected holdout evaluation requires its frozen experiment plan"
            )
        return None
    from potbot.evaluation.agentic_experiments import (
        admit_atomic_experiment,
        read_experiment_document,
    )

    if getattr(args, "judge_derived", False):
        raise InvalidInputError(
            "freeze reviewer experiments separately; no unplanned derived calls"
        )
    if getattr(args, "command", "run") == "run" and not args.store_text:
        raise InvalidInputError(
            "frozen experiment auditing requires explicit private text retention"
        )
    return admit_atomic_experiment(
        read_experiment_document(path),
        suite,
        models,
        variants=tuple(variants),
        repeat=args.repeat,
        shuffle_seed=args.shuffle_seed,
        evidence=_experiment_evidence(args),
        execution_order=getattr(args, "execution_order", "shuffled"),
    )


def _execute(
    args: argparse.Namespace,
    suite: RoleSuite,
    models: list[ModelTarget],
    variants: list[BenchmarkVariant],
    policy: HostedPolicy | None,
    *,
    run_id: str | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    attempt_allowed: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    if not 1 <= args.repeat <= 5:
        raise InvalidInputError("repeats must be between one and five")
    # Home also imports the file readers from this script alongside a released wheel.
    # Only model benchmark execution needs the new recommendation interface.
    try:
        from potbot.evaluation.agentic_model_bench import RoutingTargets
    except ImportError:
        raise InvalidInputError("Run the model benchmark with the matching Potbot source") from None
    values = getattr(args, "routing_targets", None)
    targets = RoutingTargets() if values is None else RoutingTargets(*values)
    difficulty = {
        case.id: (case.context or {}).get("difficulty", "standard") for case in suite.cases
    }
    for level in difficulty.values():
        targets.target(level)
    started_at = datetime.now(UTC).isoformat()
    experiment = _experiment_admission(args, suite, models, variants)
    review_bundle_sha256 = _review_admission(args, suite, models)
    candidate_review = _candidate_admission(args, suite, experiment)
    if candidate_review is not None and candidate_review["status"] != "declared_agreement":
        raise InvalidInputError("candidate gold review is incomplete or conflicting")
    deployment_inspection = _deployment_admission(args, suite, models)
    if deployment_inspection["status"] == "blocked":
        raise InvalidInputError("local benchmark deployment preflight is blocked")
    plan = _preflight(models, suite, variants, args.repeat)
    if not plan["matrix_attempts"] or plan["matrix_attempts"] > 1600:
        raise InvalidInputError("benchmark matrix is empty or exceeds 1600 attempts")
    dataset_audit = None
    if getattr(args, "dataset_card", None) is not None:
        from potbot.evaluation.agentic_dataset import audit_atomic_dataset

        dataset_audit = audit_atomic_dataset(suite, _read(args.dataset_card))
    if any(m.backend != "deterministic" for m in models) and not args.confirm_prompt_disclosure:
        raise InvalidInputError("running any model requires explicit prompt disclosure consent")
    if plan["possible_hosted_calls"]:
        if (
            not args.allow_paid
            or policy is None
            or not policy.allow_prompt_disclosure
            or plan["possible_hosted_calls"] > args.max_paid_calls
            or args.max_cost_microunits <= 0
        ):
            raise InvalidInputError("hosted benchmarks require policy, paid opt-in and finite caps")
        # Check the whole main matrix BEFORE sending any paid request. The
        # optional derived-judge cohort has unknown size, and is separately
        # bounded by the same running caps.
        admission = 0
        for case in suite.cases:
            for model in models:
                if model.backend != "hosted" or case.role not in model.roles:
                    continue
                assert model.provider is not None
                rule = policy.rule(model.provider, model.model)
                if (
                    rule.input_microunits_per_million <= 0
                    and rule.output_microunits_per_million <= 0
                ):
                    raise InvalidInputError("hosted benchmark price rules require a nonzero rate")
                for variant in variants:
                    packet = prompt_for_case(model.model, case, variant)
                    request, _, _ = policy.request(
                        {
                            "provider": model.provider,
                            "model": model.model,
                            "role": "coding" if case.role == "coding" else "reasoning",
                        },
                        {
                            "prompt": packet.user,
                            "system": packet.system,
                            "max_output_tokens": model.max_output_tokens,
                            "timeout_seconds": 90,
                        },
                    )
                    policy.authorize(request)
                    admission += args.repeat * rule.charge(
                        len((packet.user + packet.system).encode()) + 1024,
                        model.max_output_tokens,
                    )
        if admission > args.max_cost_microunits:
            raise InvalidInputError("whole hosted benchmark exceeds global cost allowance")
    cost_reserved = 0
    paid_attempts = 0
    transport = BenchmarkTransport(
        policy=policy,
        credentials=ServiceCredentials() if policy else None,
        local_key=os.environ.get("POTBOT_BENCH_LOCAL_KEY", "local-only"),
        measure_process_memory=experiment is not None and PROCESS_PROFILE_KEY in experiment,
    )

    def run_one(model: ModelTarget, packet: Any) -> Any:
        nonlocal cost_reserved, paid_attempts
        if model.backend == "hosted":
            assert policy is not None and model.provider is not None
            rule = policy.rule(model.provider, model.model)
            if paid_attempts >= args.max_paid_calls:
                raise InvalidInputError("total hosted benchmark call cap exhausted")
            # Policy-estimated max must be admitted before any possible network send.
            bound = rule.charge(
                len((packet.user + packet.system).encode()) + 1024, model.max_output_tokens
            )
            if cost_reserved + bound > args.max_cost_microunits:
                raise InvalidInputError("global hosted benchmark budget exhausted")
            cost_reserved += bound  # Held even on uncertain provider completion.
            paid_attempts += 1
        return transport.request(model, packet)

    randomizer = random.Random(args.shuffle_seed)
    grid = [
        (case, model, variant, trial)
        for case in suite.cases
        for model in models
        if case.role in model.roles
        for variant in variants
        for trial in range(1, args.repeat + 1)
    ]
    randomizer.shuffle(grid)
    execution_order = getattr(args, "execution_order", "shuffled")
    if execution_order not in {"shuffled", "model_blocks_v1"}:
        raise InvalidInputError("Unknown benchmark execution order")
    if execution_order == "model_blocks_v1":
        # Stable grouping preserves the randomized cell order within a model,
        # and randomizes block order. This avoids loading weights for each cell.
        model_order = list(models)
        randomizer.shuffle(model_order)
        rank = {model.id: index for index, model in enumerate(model_order)}
        grid.sort(key=lambda cell: rank[cell[1].id])
    observations: list[Observation] = []
    identity_mismatch = False
    transport_blocked = False
    paused = False
    for index, (case, model, variant, trial) in enumerate(grid, start=1):
        if attempt_allowed is not None and not attempt_allowed():
            paused = True
            break
        key = {"case_id": case.id, "model_id": model.id, "variant": variant, "trial": trial}
        if on_event:
            # Persist before dispatch: a process crash cannot later be mistaken
            # for a call that was never attempted.
            on_event({"phase": "possibly_dispatched", **key})
        row = observe_case(
            model=model,
            case=case,
            variant=variant,
            trial=trial,
            generate=run_one,
            retain_response=True,
        )
        observations.append(row)
        if on_event:
            safe_row = replace(row, response=row.response if args.store_text else None)
            on_event({"phase": "terminal", "result": safe_row.to_dict()})
        print(
            f"[Potbot benchmark] {index}/{len(grid)} {model.id} {case.role} {variant} {row.status}",
            file=sys.stderr,
        )
        if getattr(transport, "execution_blocked", False):
            transport_blocked = True
            break
        if row.status == "identity_mismatch":
            identity_mismatch = True
            break
    judge_rows: list[Observation] = []
    if args.judge_derived and not identity_mismatch and not transport_blocked and not paused:
        from potbot.evaluation.agentic_reviewers import model_revision_identity

        # Only derive a pair when independently graded outputs have different
        # correctness. Never ask a model to judge its own output.
        by_case: dict[tuple[str, str, int], list[Observation]] = {}
        for row in observations:
            if row.score is not None and row.response is not None:
                by_case.setdefault((row.case_id, row.variant, row.trial), []).append(row)
        pairs = 0
        cases = {case.id: case for case in suite.cases}
        for (case_id, observed_variant, trial), sample in sorted(by_case.items()):
            variant = cast(BenchmarkVariant, observed_variant)
            passing = [r for r in sample if r.score == 1]
            failing = [r for r in sample if r.score == 0]
            if not passing or not failing or pairs >= args.max_judge_pairs:
                continue
            first, second = passing[0], failing[0]
            if len(first.response or "") + len(second.response or "") > 12000:
                # Never silently truncate candidate evidence before judging it.
                continue
            for judge_model in models:
                source_identities = {
                    model_revision_identity(model)
                    for model in models
                    if model.id in {first.model_id, second.model_id}
                }
                if (
                    "judge" not in judge_model.roles
                    or model_revision_identity(judge_model) in source_identities
                ):
                    continue
                for reverse in (False, True):
                    jcase = judge_case(
                        f"{case_id}-{variant}-{trial}-{first.model_id}-{second.model_id}",
                        cases[case_id].task,
                        first.response or "",
                        second.response or "",
                        reference_winner="A",
                        reverse=reverse,
                    )
                    judge_key = {
                        "case_id": jcase.id,
                        "model_id": judge_model.id,
                        "variant": variant,
                        "trial": trial,
                    }
                    if on_event:
                        on_event({"phase": "possibly_dispatched", **judge_key})
                    judged = observe_case(
                        model=judge_model,
                        case=jcase,
                        variant=variant,
                        trial=trial,
                        generate=run_one,
                        retain_response=args.store_text,
                    )
                    judge_rows.append(judged)
                    if on_event:
                        on_event({"phase": "terminal", "result": judged.to_dict()})
                    if judged.status == "identity_mismatch":
                        identity_mismatch = True
                        break
                if identity_mismatch:
                    break
            pairs += 1
            if identity_mismatch:
                break
    all_rows = observations + judge_rows
    report = {
        "schema_version": 1,
        "run_id": run_id or str(uuid4()),
        "created_at": datetime.now(UTC).isoformat(),
        "suite_sha256": suite.identity,
        "model_targets_sha256": content_hash([asdict(model) for model in models]),
        "mode": "measured_reference_algorithms"
        if all(m.backend == "deterministic" for m in models)
        else "measured_requests",
        "dataset_audit": dataset_audit,
        "candidate_dataset_review": candidate_review,
        "deployment_inspection": deployment_inspection,
        "execution": {
            "status": "stopped_model_identity_mismatch"
            if identity_mismatch
            else "stopped_transport_failure"
            if transport_blocked
            else "paused_by_service"
            if paused
            else "completed",
            "scheduled_primary_attempts": len(grid),
            "unattempted_primary_attempts": len(grid) - len(observations),
            "no_automatic_replay": True,
            "returned_model_labels_authenticated": False,
        },
        "experiment_plan_sha256": experiment["plan_sha256"] if experiment else None,
        "review_bundle_sha256": review_bundle_sha256,
        "reference_runtime": None,
        "admission_ceiling_microunits": args.max_cost_microunits,
        "reserved_ceiling_microunits": cost_reserved,
        "hosted_attempted_calls": paid_attempts,
        "results": [
            replace(row, response=row.response if args.store_text else None).to_dict()
            for row in all_rows
        ],
        "summary": summarise(
            all_rows,
            minimum_samples=args.min_samples,
            routing_targets=targets,
            difficulty_by_case=difficulty,
        ),
        "judges": judge_agreement(all_rows),
        "qualified": False,
        "auto_promoted": False,
    }
    if experiment is not None and "protected_holdout" in experiment:
        report["protected_holdout"] = experiment["protected_holdout"]
    if experiment is not None and PROCESS_PROFILE_KEY in experiment:
        report[PROCESS_PROFILE_KEY] = experiment[PROCESS_PROFILE_KEY]
        report["execution_window"] = {"started_at": started_at, "finished_at": report["created_at"]}
    if experiment is not None and PROTECTED_REVIEW_KEY in experiment:
        report[PROTECTED_REVIEW_KEY] = experiment[PROTECTED_REVIEW_KEY]
    if execution_order != "shuffled":
        report["execution"]["execution_order"] = execution_order
    if any(m.backend == "loopback_ollama_v1" for m in models):
        from potbot.evaluation.agentic_ollama_transport import matrix_transport_profile

        report["transport_profiles"] = {"loopback_ollama_v1": matrix_transport_profile(variants)}
    from potbot.evaluation.agentic_openai_profile import profile_for_target

    openai_profiles = {m.id: p for m in models if (p := profile_for_target(m)) is not None}
    if openai_profiles:
        report.setdefault("transport_profiles", {})["openai_cheap_v1"] = openai_profiles
    if any(m.backend == "deterministic" for m in models):
        from potbot.evaluation.agentic_reference import reference_runtime

        report["reference_runtime"] = reference_runtime()
    return report


def _audit_retained_experiment(
    args: argparse.Namespace, suite: RoleSuite, models: list[ModelTarget], evidence: dict[str, Any]
) -> dict[str, Any]:
    from potbot.evaluation.agentic_experiments import (
        audit_atomic_experiment,
        read_experiment_document,
    )

    plan = read_experiment_document(args.experiment_plan)
    report = read_experiment_document(args.results)
    paths = [getattr(args, name, None) for name in _QUALIFICATION_REVIEWER_FILES]
    device = getattr(args, "device_observations", None)
    if evidence.get(POLICY_KEY) is None:
        if any(paths) or device is not None:
            raise InvalidInputError("Qualification evidence requires its released policy")
        return audit_atomic_experiment(plan, report, suite, models, evidence=evidence)

    from potbot.evaluation.agentic_deployment_qualification import (
        ReviewerStudy,
        audit_deployment_qualification,
    )

    if any(paths) and not all(paths):
        raise InvalidInputError("Qualification needs the complete frozen reviewer study")
    reviewer = None
    if all(paths):
        reviewer = ReviewerStudy(
            plan=read_experiment_document(args.qualification_reviewer_plan),
            report=read_experiment_document(args.qualification_reviewer_results),
            bundle=read_experiment_document(args.qualification_reviewer_bundle),
            models=_targets(args.qualification_reviewer_models),
        )
    return audit_deployment_qualification(
        plan,
        report,
        suite,
        models,
        evidence=evidence,
        reviewer=reviewer,
        device_observations=_strict_read(device, limit=64 * 1024) if device else None,
    )


def main(
    argv: list[str] | None = None,
    *,
    planned_run_id: UUID | None = None,
    emit_summary: bool = True,
    attempt_allowed: Callable[[], bool] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True)
    roster = command.add_parser(
        "export-hosted-models", help="Freeze selected discovered models without running them"
    )
    roster.add_argument(
        "--catalog", required=True, type=Path, help="Saved response from /v1/potbot/models"
    )
    roster.add_argument("--provider-policy", required=True, type=Path)
    roster.add_argument(
        "--model",
        action="append",
        required=True,
        help="Exact provider/model ID; repeat to select more",
    )
    for name in ("preflight", "run"):
        group = command.add_parser(name)
        group.add_argument("--suite", type=Path, required=True)
        group.add_argument("--models", type=Path, required=True)
        group.add_argument("--dataset-card", type=Path)
        group.add_argument("--candidate-package", type=Path)
        group.add_argument("--gold-review", type=Path)
        group.add_argument("--gold-trust", type=Path)
        group.add_argument("--gold-authentication", type=Path)
        group.add_argument("--review-bundle", type=Path)
        group.add_argument("--deployment-bindings", type=Path)
        group.add_argument("--project-root", type=Path)
        group.add_argument("--experiment-plan", type=Path)
        group.add_argument("--shadow-policy", type=Path)
        _add_holdout_arguments(group)
        group.add_argument("--shuffle-seed", type=int, default=42)
        group.add_argument(
            "--execution-order", choices=("shuffled", "model_blocks_v1"), default="shuffled"
        )
        group.add_argument("--variants", default="generic,family,model_role")
        group.add_argument("--repeat", type=int, default=1)
        if name == "run":
            group.add_argument("--output-dir", type=Path, required=True)
            group.add_argument("--provider-policy", type=Path)
            group.add_argument("--allow-paid", action="store_true")
            group.add_argument("--confirm-prompt-disclosure", action="store_true")
            group.add_argument("--max-paid-calls", type=int, default=0)
            group.add_argument("--max-cost-microunits", type=int, default=0)
            group.add_argument("--judge-derived", action="store_true")
            group.add_argument("--max-judge-pairs", type=int, default=8)
            group.add_argument("--min-samples", type=int, default=12)
            group.add_argument(
                "--routing-targets",
                nargs=3,
                type=int,
                metavar=("SIMPLE", "STANDARD", "COMPLEX"),
                help="Minimum reliability percentages by query difficulty (default 99 95 90)",
            )
            group.add_argument("--store-text", action="store_true")
    for name in ("prepare-experiment", "audit-experiment", "shadow-routing"):
        experiment_command = command.add_parser(name)
        experiment_command.add_argument("--suite", type=Path, required=True)
        experiment_command.add_argument("--models", type=Path, required=True)
        experiment_command.add_argument("--output", type=Path, required=True)
        for binding in (
            "candidate-package",
            "gold-review",
            "gold-trust",
            "gold-authentication",
            "dataset-card",
            "deployment-bindings",
            "review-bundle",
            "shadow-policy",
        ):
            experiment_command.add_argument("--" + binding, type=Path)
        _add_holdout_arguments(experiment_command)
        if name == "prepare-experiment":
            experiment_command.add_argument("--measure-ollama-process-memory", action="store_true")
            experiment_command.add_argument("--variants", default="generic,family,model_role")
            experiment_command.add_argument("--repeat", type=int, default=1)
            experiment_command.add_argument("--shuffle-seed", type=int, default=42)
            experiment_command.add_argument(
                "--execution-order", choices=("shuffled", "model_blocks_v1"), default="shuffled"
            )
        else:
            experiment_command.add_argument("--experiment-plan", type=Path, required=True)
            experiment_command.add_argument("--results", type=Path, required=True)
            if name == "audit-experiment":
                for attachment in _QUALIFICATION_REVIEWER_FILES:
                    experiment_command.add_argument("--" + attachment.replace("_", "-"), type=Path)
                experiment_command.add_argument("--device-observations", type=Path)
    holdout = command.add_parser("prepare-holdout-protocol")
    holdout.add_argument("--deployment-qualification-policy", type=Path)
    for item in ("development-suite", "models", "gold-assignment", "gold-trust", "output"):
        holdout.add_argument("--" + item, type=Path, required=True)
    holdout.add_argument("--variants", default="generic,family,model_role")
    holdout.add_argument("--repeat", type=int, default=1)
    holdout.add_argument("--shuffle-seed", type=int, default=42)
    holdout.add_argument(
        "--execution-order", choices=("shuffled", "model_blocks_v1"), default="shuffled"
    )
    prepare = command.add_parser("prepare-atomic-dataset")
    prepare.add_argument("--suite", type=Path, required=True)
    prepare.add_argument("--provenance", type=Path, required=True)
    prepare.add_argument("--controls", type=Path, required=True)
    prepare.add_argument("--output-dir", type=Path, required=True)
    gold = command.add_parser("audit-atomic-gold-review")
    gold.add_argument("--candidate-package", type=Path, required=True)
    gold.add_argument("--gold-review", type=Path)
    gold.add_argument("--output", type=Path, required=True)
    gold.add_argument("--gold-trust", type=Path)
    gold.add_argument("--gold-authentication", type=Path)
    assignment = command.add_parser("prepare-atomic-gold-assignment")
    assignment.add_argument("--candidate-package", type=Path, required=True)
    assignment.add_argument("--gold-trust", type=Path, required=True)
    assignment.add_argument("--output-dir", type=Path, required=True)
    response = command.add_parser("prepare-atomic-gold-response")
    for item in ("gold-assignment", "gold-trust", "review-request", "gold-review", "author-proof"):
        response.add_argument("--" + item, type=Path, required=True)
    response.add_argument("--output", type=Path, required=True)
    build = command.add_parser("build-review-suite")
    build.add_argument("--suite", required=True, type=Path)
    build.add_argument("--models", required=True, type=Path)
    build.add_argument("--results", required=True, type=Path)
    build.add_argument("--first", required=True)
    build.add_argument("--second", required=True)
    build.add_argument("--source-variant", default="generic")
    build.add_argument("--source-trial", type=int, default=1)
    build.add_argument("--variants", default="generic,family,model_role")
    build.add_argument("--repeat", type=int, default=1)
    build.add_argument("--output-dir", required=True, type=Path)
    build.add_argument("--holdout-custody", type=Path)
    calibration = command.add_parser("calibrate-reviewers")
    calibration.add_argument("--holdout-custody", type=Path)
    calibration.add_argument("--review-bundle", required=True, type=Path)
    calibration.add_argument("--models", required=True, type=Path)
    calibration.add_argument("--results", required=True, type=Path)
    calibration.add_argument("--variants", default="generic,family,model_role")
    calibration.add_argument("--repeat", type=int, default=1)
    calibration.add_argument("--minimum-pairs", type=int, default=12)
    calibration.add_argument("--output", required=True, type=Path)
    pin = command.add_parser("pin-reference")
    pin.add_argument("--output", required=True, type=Path)
    audit = command.add_parser("audit-atomic-suite")
    audit.add_argument("--suite", type=Path, required=True)
    audit.add_argument("--dataset-card", type=Path, required=True)
    audit.add_argument("--output", type=Path, required=True)
    compare = command.add_parser("compare-atomic")
    compare.add_argument("--suite", required=True, type=Path)
    compare.add_argument("--models", required=True, type=Path)
    compare.add_argument("--results", required=True, type=Path)
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.add_argument("--variants", default="generic,family,model_role")
    compare.add_argument("--repeat", type=int, default=1)
    compare.add_argument("--minimum-cases", type=int, default=12)
    compare.add_argument("--output", required=True, type=Path)
    public_workflow = command.add_parser(
        "prepare-public-workflow-suite",
        help="Write the built-in synthetic workflow cases without network calls.",
    )
    public_workflow.add_argument("--output", required=True, type=Path)
    public_workflow.add_argument(
        "--corpus",
        choices=("frozen-v1", "steering-judging-heldout-v1"),
        default="frozen-v1",
        help="Select a public development-only corpus (default: frozen 157-case suite).",
    )
    matched = command.add_parser(
        "compare-public-workflow-runs",
        help="Compare exact matched public synthetic receipt cases; never start a benchmark.",
    )
    matched.add_argument("--schema", required=True, choices=("samba-ollama-v1",))
    matched.add_argument("--left-run", required=True, type=Path)
    matched.add_argument("--left-model", required=True)
    matched.add_argument("--right-run", required=True, type=Path)
    matched.add_argument("--right-model", required=True)
    monitor = command.add_parser("monitor")
    monitor.add_argument("--history-dir", required=True, type=Path)
    monitor.add_argument("--output", required=True, type=Path)
    monitor.add_argument(
        "--events", type=Path, help="Optional bounded workflow/assumption health JSON"
    )
    try:
        args = parser.parse_args(argv)
        if planned_run_id is not None and not isinstance(planned_run_id, UUID):
            raise InvalidInputError("A scheduled benchmark needs a UUID run identity")
        if attempt_allowed is not None and (args.command != "run" or args.judge_derived):
            raise InvalidInputError("A supervised benchmark must use its frozen primary matrix")
        if hasattr(args, "holdout_release"):
            _check_holdout_paths(args)
        if args.command == "prepare-public-workflow-suite":
            from potbot.evaluation.agentic_model_bench import vars_case
            from potbot.evaluation.public_workflow_cases import (
                SOURCE_CASES_SHA256,
                prepare_public_workflow_suite,
            )

            if args.corpus == "steering-judging-heldout-v1":
                from potbot.evaluation.public_steering_judging_holdout import (
                    SOURCE_CASES_SHA256 as heldout_digest,
                )
                from potbot.evaluation.public_steering_judging_holdout import (
                    prepare_heldout_suite,
                )

                public_suite = prepare_heldout_suite()
                source_cases_digest = heldout_digest
            else:
                public_suite = prepare_public_workflow_suite()
                source_cases_digest = SOURCE_CASES_SHA256
            _private_write(
                args.output,
                canonical_json(
                    {
                        "id": public_suite.id,
                        "schema_version": public_suite.schema_version,
                        "cases": [vars_case(case) for case in public_suite.cases],
                    }
                )
                + "\n",
            )
            print(
                canonical_json(
                    {
                        "suite_id": public_suite.id,
                        "suite_sha256": public_suite.identity,
                        "source_cases_sha256": source_cases_digest,
                        "cases": len(public_suite.cases),
                        "network_started": False,
                        "qualified": False,
                    }
                )
            )
            return 0
        if args.command == "compare-public-workflow-runs":
            from potbot.evaluation.public_workflow_diagnostics import compare_public_workflow_runs

            print(
                canonical_json(
                    compare_public_workflow_runs(
                        args.left_run, args.left_model, args.right_run, args.right_model
                    )
                )
            )
            return 0
        if args.command == "export-hosted-models":
            from potbot.evaluation.hosted_benchmark_roster import benchmark_roster
            from potbot.models.providers.contracts import ProviderAPIError
            from potbot.models.providers.protocols import parse_json

            limit = 12 * 1024 * 1024
            with args.catalog.open("rb") as stream:
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise InvalidInputError("Benchmark catalogue exceeds its size limit.")
            try:
                catalogue = parse_json(raw.decode("utf-8"))
            except ProviderAPIError:
                raise InvalidInputError("Benchmark catalogue is not valid JSON.") from None

            print(
                canonical_json(
                    benchmark_roster(
                        catalogue,
                        args.model,
                        HostedPolicy.read(args.provider_policy),
                    )
                )
            )
            return 0
        if args.command == "prepare-holdout-protocol":
            from potbot.evaluation.agentic_holdout import (
                holdout_release_message,
                prepare_holdout_protocol,
            )

            protocol = prepare_holdout_protocol(
                RoleSuite.from_dict(_strict_read(args.development_suite)),
                _targets(args.models),
                variants=tuple(_parsed_variants(args.variants)),
                repeat=args.repeat,
                shuffle_seed=args.shuffle_seed,
                execution_order=args.execution_order,
                assignment=_strict_read(args.gold_assignment, limit=64 * 1024),
                trust=_strict_read(args.gold_trust, limit=64 * 1024),
                qualification=_strict_read(args.deployment_qualification_policy, limit=64 * 1024)
                if args.deployment_qualification_policy
                else None,
            )
            _private_write(
                args.output,
                canonical_json(
                    {
                        "protocol_sha256": content_hash(protocol),
                        "protocol": protocol,
                        "signing_message": holdout_release_message(protocol),
                    }
                )
                + "\n",
            )
            print("Prepared the holdout protocol for independent release.")
            return 0
        if args.command in {"prepare-experiment", "audit-experiment", "shadow-routing"}:
            from potbot.evaluation.agentic_experiments import (
                freeze_atomic_experiment,
                read_experiment_document,
            )

            suite = RoleSuite.from_dict(_strict_read(args.suite))
            models = _targets(args.models)
            evidence = _experiment_evidence(args)
            if args.command == "prepare-experiment":
                payload = freeze_atomic_experiment(
                    suite,
                    models,
                    variants=tuple(_parsed_variants(args.variants)),
                    repeat=args.repeat,
                    shuffle_seed=args.shuffle_seed,
                    evidence=evidence,
                    execution_order=args.execution_order,
                    measure_process_memory=args.measure_ollama_process_memory,
                )
            elif args.command == "shadow-routing":
                from potbot.evaluation.agentic_shadow import evaluate_atomic_shadow

                payload = evaluate_atomic_shadow(
                    evidence.get("shadow_policy"),
                    read_experiment_document(args.experiment_plan),
                    read_experiment_document(args.results),
                    suite,
                    models,
                    evidence=evidence,
                )
            else:
                payload = _audit_retained_experiment(args, suite, models, evidence)
            _private_write(args.output, canonical_json(payload) + "\n")
            summary = {"plan_sha256": payload.get("plan_sha256"), "qualified": False}
            qualification = payload.get("deployment_qualification")
            if qualification is not None:
                summary["evidence_ready_for_operator_review"] = qualification[
                    "evidence_ready_for_operator_review"
                ]
                summary["blockers"] = qualification["blockers"]
            print(json.dumps(summary))
            return (
                2
                if (
                    payload.get("complete_for_analysis") is False
                    or payload.get("all_offline_limits_met") is False
                    or summary.get("evidence_ready_for_operator_review") is False
                )
                else 0
            )
        if args.command == "prepare-atomic-dataset":
            from potbot.evaluation.agentic_candidate_dataset import (
                gold_review_request,
                prepare_candidate_package,
            )

            package = prepare_candidate_package(
                RoleSuite.from_dict(_strict_read(args.suite)),
                _strict_read(args.provenance),
                _strict_read(args.controls),
            )
            request = gold_review_request(package)
            args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            _private_write(
                args.output_dir / "candidate-package.json", canonical_json(package) + "\n"
            )
            _private_write(args.output_dir / "review-request.json", canonical_json(request) + "\n")
            print(
                json.dumps(
                    {
                        "package_sha256": package["package_sha256"],
                        "case_count": len(package["suite"]["cases"]),
                        "qualified": False,
                    }
                )
            )
            return 0
        if args.command == "prepare-atomic-gold-assignment":
            from potbot.evaluation.agentic_candidate_dataset import gold_review_request
            from potbot.evaluation.agentic_gold_authentication import (
                author_signing_message,
                prepare_gold_assignment,
            )

            package = _strict_read(args.candidate_package)
            trust = _strict_read(args.gold_trust, limit=64 * 1024)
            assignment_record, opening = prepare_gold_assignment(package, trust)
            args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            _private_write(
                args.output_dir / "gold-assignment.json", canonical_json(assignment_record) + "\n"
            )
            _private_write(
                args.output_dir / "private-opening.json",
                canonical_json({"opening": opening}) + "\n",
            )
            _private_write(
                args.output_dir / "review-request.json",
                canonical_json(gold_review_request(package)) + "\n",
            )
            _private_write(
                args.output_dir / "author-message.txt",
                author_signing_message(assignment_record, trust),
            )
            print(json.dumps({"assignment_sha256": content_hash(assignment_record)}))
            return 0
        if args.command == "prepare-atomic-gold-response":
            from potbot.evaluation.agentic_gold_authentication import reviewer_signing_message

            message = reviewer_signing_message(
                _strict_read(args.gold_assignment, limit=64 * 1024),
                _strict_read(args.gold_trust, limit=64 * 1024),
                _strict_read(args.review_request),
                _strict_read(args.gold_review),
                _strict_read(args.author_proof, limit=64 * 1024),
            )
            _private_write(args.output, message)
            print("Verified author commitment and prepared the reviewer signing message.")
            return 0
        if args.command == "audit-atomic-gold-review":
            from potbot.evaluation.agentic_candidate_dataset import audit_candidate_review

            package = _strict_read(args.candidate_package)
            review = _strict_read(args.gold_review) if args.gold_review else None
            gold_evidence = _gold_evidence(args)
            if gold_evidence:
                from potbot.evaluation.agentic_gold_authentication import authenticate_gold_review

                report = authenticate_gold_review(
                    package,
                    review,
                    gold_evidence["gold_trust"],
                    gold_evidence["gold_authentication"],
                )
            else:
                report = audit_candidate_review(package, review)
            _private_write(args.output, canonical_json(report) + "\n")
            print(
                json.dumps(
                    {
                        "status": report["status"],
                        "case_count": report["case_count"],
                        "reviewer_identity_authenticated": report[
                            "reviewer_identity_authenticated"
                        ],
                        "qualified": False,
                    }
                )
            )
            return 0 if report["status"] == "declared_agreement" else 2
        if args.command == "build-review-suite":
            from potbot.evaluation.agentic_experiments import read_experiment_document
            from potbot.evaluation.agentic_holdout import verify_holdout_custody
            from potbot.evaluation.agentic_reviewers import build_reviewer_bundle

            if args.holdout_custody is not None:
                verify_holdout_custody(
                    args.holdout_custody,
                    inputs=[args.suite, args.results],
                    output_directories=[args.output_dir.parent],
                )
            report = read_experiment_document(args.results)
            if (
                isinstance(report, dict)
                and "protected_holdout" in report
                and args.holdout_custody is None
            ):
                raise InvalidInputError(
                    "Protected reviewer construction requires evaluator custody"
                )
            payload = build_reviewer_bundle(
                report,
                RoleSuite.from_dict(_read(args.suite)),
                _targets(args.models),
                first=args.first,
                second=args.second,
                variants=tuple(_parsed_variants(args.variants)),
                repeat=args.repeat,
                source_variant=args.source_variant,
                source_trial=args.source_trial,
            )
            args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            _private_write(args.output_dir / "review-bundle.json", canonical_json(payload) + "\n")
            _private_write(
                args.output_dir / "review-suite.json", canonical_json(payload["suite"]) + "\n"
            )
            print(
                json.dumps(
                    {
                        "bundle_sha256": payload["bundle_sha256"],
                        "source_tasks": len(payload["pairs"]),
                        "output_dir": str(args.output_dir),
                        "qualified": False,
                    }
                )
            )
            return 0
        if args.command == "calibrate-reviewers":
            from potbot.evaluation.agentic_experiments import read_experiment_document
            from potbot.evaluation.agentic_holdout import verify_holdout_custody
            from potbot.evaluation.agentic_reviewers import calibrate_reviewers

            if args.holdout_custody is not None:
                verify_holdout_custody(
                    args.holdout_custody,
                    inputs=[args.review_bundle, args.results],
                    output_directories=[args.output.parent],
                )
            bundle = _review_bundle(args)
            assert bundle is not None
            payload = calibrate_reviewers(
                bundle,
                read_experiment_document(args.results),
                _targets(args.models),
                variants=tuple(_parsed_variants(args.variants)),
                repeat=args.repeat,
                minimum_pairs=args.minimum_pairs,
            )
            _private_write(args.output, canonical_json(payload) + "\n")
            print("Reviewer calibration retained; no model calls or routing changes.")
            return 0
        if args.command == "pin-reference":
            from potbot.evaluation.agentic_reference import (
                REFERENCE_MODEL,
                REFERENCE_ROLES,
                reference_identity,
            )

            target = ModelTarget(
                "atomic-reference",
                REFERENCE_MODEL,
                "deterministic",
                REFERENCE_ROLES,
                reference_identity(),
            )
            _private_write(
                args.output,
                canonical_json(
                    {
                        "schema_version": 1,
                        "models": [asdict(target)],
                    }
                )
                + "\n",
            )
            print("Reference source pin retained; no model or network request.")
            return 0
        if args.command == "audit-atomic-suite":
            from potbot.evaluation.agentic_dataset import audit_atomic_dataset

            payload = audit_atomic_dataset(
                RoleSuite.from_dict(_read(args.suite)), _read(args.dataset_card)
            )
            _private_write(args.output, canonical_json(payload) + "\n")
            print("Atomic fixture integrity audited; independent gold review remains pending.")
            return 0
        if args.command == "compare-atomic":
            from potbot.evaluation.agentic_atomic_bench import compare_atomic

            payload = compare_atomic(
                _read(args.results, limit=16 * 1024 * 1024),
                RoleSuite.from_dict(_read(args.suite)),
                _targets(args.models),
                baseline=args.baseline,
                candidate=args.candidate,
                variants=tuple(_parsed_variants(args.variants)),
                repeat=args.repeat,
                minimum_cases=args.minimum_cases,
            )
            _private_write(args.output, canonical_json(payload) + "\n")
            print("Atomic comparison retained; no model calls or routing changes.")
            return 0
        if args.command == "monitor":
            inputs = sorted(args.history_dir.glob("*/report.json"))
            if len(inputs) > 500:
                raise InvalidInputError("monitor has too many reports")
            documents = [_read(p, limit=4 * 1024 * 1024) for p in inputs]
            documents.sort(key=lambda d: d.get("created_at", ""))
            payload = monitor_history(documents)
            if args.events is not None:
                entries = _read(args.events, limit=2 * 1024 * 1024)
                if (
                    not isinstance(entries, dict)
                    or set(entries) != {"schema_version", "events"}
                    or entries["schema_version"] != 1
                    or not isinstance(entries["events"], list)
                    or len(entries["events"]) > 10000
                ):
                    raise InvalidInputError("monitor requires bounded versioned events")
                payload["workflow_and_assumptions"] = review_health_events(
                    [HealthEvent.from_dict(item) for item in entries["events"]]
                )
            _private_write(args.output, canonical_json(payload) + "\n")
            print(f"Audited {len(documents)} report(s); recommendations remain advisory.")
            return 0
        suite_doc = _strict_read(args.suite) if args.holdout_custody else _read(args.suite)
        suite = RoleSuite.from_dict(suite_doc)
        models = _targets(args.models)
        variants = _parsed_variants(args.variants)
        if not 1 <= args.repeat <= 5:
            raise InvalidInputError("invalid repeat count")
        if args.command == "preflight":
            experiment = _experiment_admission(args, suite, models, variants)
            review_bundle_sha256 = _review_admission(args, suite, models)
            plan = _preflight(models, suite, variants, args.repeat)
            plan["deployment_inspection"] = _deployment_admission(args, suite, models)
            plan["candidate_dataset_review"] = _candidate_admission(args, suite, experiment)
            plan["experiment_plan_sha256"] = experiment["plan_sha256"] if experiment else None
            if experiment is not None and "protected_holdout" in experiment:
                plan["protected_holdout"] = experiment["protected_holdout"]
            if experiment is not None and PROCESS_PROFILE_KEY in experiment:
                plan[PROCESS_PROFILE_KEY] = experiment[PROCESS_PROFILE_KEY]
            if review_bundle_sha256 is not None:
                plan["review_bundle_sha256"] = review_bundle_sha256
            if args.dataset_card is not None:
                from potbot.evaluation.agentic_dataset import audit_atomic_dataset

                plan["dataset_audit"] = audit_atomic_dataset(suite, _read(args.dataset_card))
            print(json.dumps(plan, indent=2))
            candidate_review = plan["candidate_dataset_review"]
            return (
                2
                if (
                    plan["deployment_inspection"]["status"] == "blocked"
                    or (
                        candidate_review is not None
                        and candidate_review["status"] != "declared_agreement"
                    )
                )
                else 0
            )
        if (
            not 1 <= args.max_judge_pairs <= 30
            or not 1 <= args.min_samples <= 10000
            or not 0 <= args.max_paid_calls <= 2000
            or not 0 <= args.max_cost_microunits <= 10**12
        ):
            raise InvalidInputError("invalid judge or evidence minimum")
        experiment = _experiment_admission(args, suite, models, variants)
        policy = HostedPolicy.read(args.provider_policy) if args.provider_policy else None
        from potbot.evaluation.hosted_benchmark_roster import verify_benchmark_roster_policy

        verify_benchmark_roster_policy(models, policy)
        run_id = str(planned_run_id or uuid4())
        destination = args.output_dir / run_id
        if experiment is not None and (
            "protected_holdout" in experiment or PROTECTED_REVIEW_KEY in experiment
        ):
            destination.mkdir(mode=0o700)
        _private_write(
            destination / "run.json",
            canonical_json(
                {
                    "schema_version": 1,
                    "run_id": run_id,
                    "suite_sha256": suite.identity,
                    "status": "started",
                    "experiment_plan_sha256": experiment["plan_sha256"] if experiment else None,
                    "no_automatic_replay": True,
                }
            )
            + "\n",
        )
        if experiment is not None:
            _private_write(destination / "experiment-plan.json", canonical_json(experiment) + "\n")
        journal = destination / "attempts.jsonl"
        # Durable per-attempt journal; incomplete calls are uncertain. A
        # restart must create a NEW run, never append or replay a paid request.
        journal_fd = os.open(str(journal), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(journal_fd, "w", encoding="utf-8") as handle:

            def on_event(event: dict[str, Any]) -> None:
                handle.write(canonical_json(event) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

            report = _execute(
                args,
                suite,
                models,
                variants,
                policy,
                run_id=run_id,
                on_event=on_event,
                attempt_allowed=attempt_allowed,
            )
        _private_write(destination / "report.json", canonical_json(report) + "\n")
        _private_write(destination / "comparison.html", _report_html(report))
        if emit_summary:
            print(
                json.dumps(
                    {
                        "run_id": report["run_id"],
                        "report_dir": str(destination),
                        "n_attempts": len(report["results"]),
                        "qualified": False,
                    },
                    indent=2,
                )
            )
        return 0 if report["execution"]["status"] == "completed" else 2
    except (
        InvalidInputError,
        ScopeDeniedError,
        SchemaViolationError,
        ValueError,
        OSError,
        TypeError,
        UnicodeError,
        KeyError,
    ):
        # Do not print raw task/prompt/provider errors, credentials or file contents.
        parser.exit(
            2, "Benchmark configuration or execution failed; inspect safe local configuration.\n"
        )


if __name__ == "__main__":
    raise SystemExit(main())
