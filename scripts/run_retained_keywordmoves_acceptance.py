#!/usr/bin/env python3
"""Operator-only replay of retained native Search Console and keyword evidence.

No model, account session, network request, publishing or register update.
The output directory contains private results; only its aggregate summary is
suitable for public acceptance documentation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

from potbot.controller.keywordmoves_workflows import (
    OFFLINE_OPERATIONS,
    KeywordMovesWorkflow,
    WorkflowExecutionPolicy,
    WorkflowPlan,
    WorkflowStep,
)


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def fingerprint(paths: list[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_number(actual, expected) -> None:
    if expected is None:
        if actual is not None:
            raise ValueError("Missing native data was not retained as null")
    elif type(actual) not in (int, float) or not math.isclose(actual, expected, abs_tol=1e-10):
        raise ValueError("Native comparison metric disagrees with source")


def verify_comparison(before: dict, after: dict, result: dict, dimension: str) -> int:
    """Independent exact dimension and numerical receipt check."""
    old = {r["dimensions"][dimension]: r for r in before["rows"]}
    new = {r["dimensions"][dimension]: r for r in after["rows"]}
    wanted = {k for k in old.keys() | new.keys() if k}
    rows = result["keywords"]
    labels = [r["metadata"]["dimensions"][dimension] for r in rows]
    if set(labels) != wanted or len(labels) != len(wanted):
        raise ValueError("Returned comparison rows were truncated, omitted or repeated")
    metadata = result["metadata"]
    if (
        metadata["output_truncated"]
        or metadata["candidate_count"] != len(wanted)
        or metadata["before_period"] != [before["start_date"], before["end_date"]]
        or metadata["after_period"] != [after["start_date"], after["end_date"]]
    ):
        raise ValueError("Comparison cohort or completeness mismatch")
    units = {
        "clicks": ("count", "count_change"),
        "impressions": ("count", "count_change"),
        "ctr": ("fraction_0_1", "percentage_points"),
        "position": ("position_1_based", "position_change_lower_is_better"),
    }
    for key, row in zip(labels, rows, strict=True):
        evidence = row["evidence"]
        by_metric = {e["metric"]: e for e in evidence}
        if len(by_metric) != len(evidence) or len(evidence) != 12:
            raise ValueError("Comparison metrics missing or repeated")
        for metric, (unit, change_unit) in units.items():
            x = old.get(key, {}).get(metric)
            y = new.get(key, {}).get(metric)
            change = (y - x) if x is not None and y is not None else None
            if change is not None and metric == "ctr":
                change *= 100
            for suffix, expected, expected_unit in (
                ("before", x, unit),
                ("after", y, unit),
                ("change", change, change_unit),
            ):
                item = by_metric[f"{metric}_{suffix}"]
                if item["unit"] != expected_unit:
                    raise ValueError("Source metric unit was changed")
                check_number(item["value"], expected)
    return len(rows)


def deny_transport(*args, **kwargs):
    raise RuntimeError("Network transport prohibited for retained-source acceptance")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keywordmoves-checkout", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trust-local-source", action="store_true")
    args = parser.parse_args()
    if not args.trust_local_source:
        parser.error("This host-run acceptance explicitly imports trusted local source")
    source = args.keywordmoves_checkout.resolve(strict=True)
    inputs = args.inputs.resolve(strict=True)
    output = args.output.resolve()
    if any(output.is_relative_to(p) for p in (source, inputs, Path(__file__).resolve().parents[1])):
        parser.error(
            "Choose a fresh private output folder outside both repositories and input data"
        )
    if output.exists():
        parser.error("Output must not exist")
    head = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout.strip()
    package = source / "src" / "keywordmoves"
    py = list(package.rglob("*.py"))
    if not py:
        parser.error("No local KeywordMoves source")
    source_hash = fingerprint(py, package)
    sys.path.insert(0, str(source / "src"))
    from keywordmoves.models import ExecutionContext, PluginRequest
    from keywordmoves.online.google_search import GoogleSearchPlugin
    from keywordmoves.registry import LLMRegistry, PluginRegistry

    registry, llms = PluginRegistry(), LLMRegistry()
    google = GoogleSearchPlugin(transport=deny_transport)
    periods = [(a, b) for a in ("7d", "28d") for b in ("query", "page")]
    files = [
        inputs / f"{a}-{b}-{w}-canonical.json" for a, b in periods for w in ("previous", "current")
    ]
    files.append(inputs / "reviewed-source-observations.json")
    input_hash = fingerprint(files, inputs)
    local = frozenset({("google-search", "gsc-compare"), ("google-search", "gsc-opportunities")})
    options = (("limit", 500),)
    approval = "retained-source-only"
    steps = [
        WorkflowStep(
            f"window-{a}-{b}",
            "google-search",
            "gsc-compare",
            (f"file:{a}-{b}-previous-canonical.json", f"file:{a}-{b}-current-canonical.json"),
            options=options,
            approval=approval,
        )
        for a, b in periods
    ]
    steps += [
        WorkflowStep(
            "opportunities",
            "google-search",
            "gsc-opportunities",
            ("file:28d-query-current-canonical.json",),
            options=options
            + (("min_impressions", 5), ("min_position", 1), ("max_position", 20), ("max_ctr", 0.1)),
            approval=approval,
        ),
        WorkflowStep(
            "reviewed-keywords",
            "observed-evidence",
            "import-observations",
            ("file:reviewed-source-observations.json",),
        ),
    ]
    plan = WorkflowPlan(head, "Retained native monitoring acceptance", tuple(steps))
    policy = WorkflowExecutionPolicy(OFFLINE_OPERATIONS | local, frozenset({approval}))
    count = 0

    def invoke(*, plugin, operation, inputs: tuple[Path, ...], keywords, options):
        nonlocal count
        allowed = {
            ("google-search", "gsc-compare"): 2,
            ("google-search", "gsc-opportunities"): 1,
            ("observed-evidence", "import-observations"): 1,
        }
        if len(inputs) != allowed.get((plugin, operation), -1) or keywords:
            raise ValueError("Only named, fixed local file operations admitted")
        selected = google if plugin == "google-search" else registry.get(plugin)
        response = selected.run(
            PluginRequest(operation, inputs=inputs, keywords=keywords, options=options),
            ExecutionContext(llms=llms),
        ).to_dict()
        if plugin == "google-search" and (
            response["metadata"].get("live_query_performed") is not False
            or response["metadata"].get("request_count") != 0
        ):
            raise ValueError("No external calls allowed")
        count += 1
        return response

    flow = KeywordMovesWorkflow(
        plan=plan, input_root=inputs, output_root=output, invoke=invoke, policy=policy
    )
    result = flow.run()
    if result.status != "completed" or count != len(steps):
        raise ValueError("Incomplete workflow")
    summary = {}
    for a, b in periods:
        before = read(inputs / f"{a}-{b}-previous-canonical.json")
        after = read(inputs / f"{a}-{b}-current-canonical.json")
        summary[f"{a}-{b}"] = verify_comparison(
            before, after, read(output / "results" / f"window-{a}-{b}.json"), b
        )
    opportunity_rows = read(output / "results" / "opportunities.json")["keywords"]
    opportunities = read(inputs / "28d-query-current-canonical.json")["rows"]
    expected = {
        r["dimensions"]["query"]
        for r in opportunities
        if r["dimensions"]["query"]
        and all(r[k] is not None for k in ("impressions", "position", "ctr"))
        and r["impressions"] >= 5
        and 1 <= r["position"] <= 20
        and r["ctr"] <= 0.1
    }
    if {r["phrase"] for r in opportunity_rows} != expected or len(opportunity_rows) != len(
        expected
    ):
        raise ValueError("Opportunity filter disagrees with retained evidence")
    summary["opportunities"] = len(expected)
    summary["reviewed-keywords"] = len(
        read(output / "results" / "reviewed-keywords.json")["keywords"]
    )
    resumed = flow.run(resume=True)
    if resumed.artifacts != result.artifacts or count != len(steps):
        raise ValueError("Resume redispatched or changed evidence")
    if fingerprint(files, inputs) != input_hash or fingerprint(py, package) != source_hash:
        raise ValueError("Inputs or loaded source changed during execution")
    report = {
        "schema": "potbot-retained-workload-acceptance/1",
        "status": "completed",
        "source_commit": head,
        "source_tree_sha256": source_hash,
        "stage_counts": summary,
        "workflow_steps": count,
        "resume_dispatches": 0,
        "external_requests": 0,
        "live_models": 0,
        "native_account_verified": False,
        "model_qualified": False,
    }
    with (output / "aggregate-report.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
