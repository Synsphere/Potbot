"""Offline matched comparisons and advisory evaluator selection; no inference."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from statistics import mean, median

from potbot.evaluation.advanced_semantic_probes import CALIBRATION, calibration_cases
from potbot.evaluation.paraphrase_probes import OUTCOMES
from potbot.evaluation.semantic_probes import RELATIONS


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def read(path):
    if path.stat().st_size > 64_000_000:
        raise ValueError("Comparison input exceeds bound")
    return json.loads(path.read_text(encoding="utf-8"))


def checked(manifest, report):
    if (
        manifest["plan_sha256"] != report["identity"]
        or manifest["suite_sha256"] != report["suite_sha256"]
        or manifest["suite"] != report["schema"]
        or manifest["profile"] != report["profile"]
        or manifest["difficulty"] != report["tier"]
        or manifest["split"] != report["split"]
        or manifest["target"] != report["target"]
        or digest(manifest["cases"]) != manifest["suite_sha256"]
    ):
        raise ValueError("Manifest and report differ")
    refs = {r["id"]: r["reference"] for r in manifest["cases"]}
    grades = {g["case_id"]: g for g in report["grades"]}
    if (
        not refs
        or len(refs) != len(manifest["cases"])
        or len(grades) != len(report["grades"])
        or not grades.keys() <= refs.keys()
        or report["horizon"] != len(refs)
        or report["scored"] != len(grades)
    ):
        raise ValueError("Invalid case coverage")
    for cid, g in grades.items():
        if g["mode"] != refs[cid]["mode"] or g["outcome"] not in OUTCOMES:
            raise ValueError("Invalid grade")
    return refs, grades


def _group(ref):
    # Preserve dependency among relations from the same source, reversals,
    # and repeated prompts. Pair both ByteFables codec arms by payload group.
    cid = ref["case_id"]
    if cid.startswith("bf-"):
        return "bf-" + cid.split("-")[1]
    if cid.startswith("lex-"):
        return cid.rsplit("-", 1)[0]
    return ref["source"]


def _bounds(outcomes):
    n = len(outcomes)
    correct = outcomes.count("correct")
    unresolved = sum(x in ("unscored", "needs_review") for x in outcomes)
    return [correct / n, (correct + unresolved) / n] if n else [None, None]


def _metric(values):
    v = [x for x in values if type(x) in (int, float) and math.isfinite(x) and x >= 0]
    return {
        "reported": len(v),
        "median": median(v) if v else None,
        "maximum_observed": max(v) if v else None,
        "sum_known": sum(v) if v else None,
    }


def _device_summary(grades):
    rows = defaultdict(list)
    attempts = 0
    for grade in grades:
        sample = grade.get("device_vram")
        if sample is None:
            continue
        attempts += 1
        for device, evidence in sample["devices"].items():
            rows[device].append(evidence["maximum_observed_bytes"])
    return {
        "attempts_measured": attempts,
        "whole_device_maximum_observed_bytes": {k: max(v) for k, v in rows.items()},
        "scope": "Whole device; includes unrelated processes; not exact peak or model-attributed memory",
    }


def compare(runs):
    common = None
    records = []
    seen = set()
    for manifest, report in runs:
        refs, grades = checked(manifest, report)
        fixture = digest(list(refs.values()))
        contract = (
            report["schema"],
            report["tier"],
            report["split"],
            fixture,
            digest(manifest.get("sampling")),
            manifest.get("measure_process_memory", False),
            manifest.get("measure_device_vram", False),
            manifest["target"]["max_output_tokens"],
        )
        if common is not None and common != contract:
            raise ValueError(
                "Compare only matched original cases, settings, output budgets and split"
            )
        common = contract
        if report["identity"] in seen:
            raise ValueError("Duplicate run")
        seen.add(report["identity"])
        modes = {}
        for mode in sorted({r["mode"] for r in refs.values()}):
            selected = [cid for cid, r in refs.items() if r["mode"] == mode]
            outcomes = [grades.get(cid, {}).get("outcome", "unscored") for cid in selected]
            modes[mode] = {
                "planned": len(selected),
                "outcomes": dict(Counter(outcomes)),
                "correct_fraction_bounds": _bounds(outcomes),
            }
        records.append((report, refs, grades, modes))
    if not records:
        raise ValueError("At least one run required")
    # Matched descriptive bootstrap for closed-label cases, by fixture group.
    # Never treat an unreviewed generation as a known semantic error.
    comparisons = []
    for i, (a, refs, ag, _) in enumerate(records):
        for b, _, bg, _ in records[i + 1 :]:
            groups = defaultdict(list)
            eligible = defaultdict(list)
            for cid, ref in refs.items():
                if ref["mode"] == "generation":
                    continue
                group = _group(ref)
                eligible[group].append(cid)
            for group, cids in eligible.items():
                if not all(cid in ag and cid in bg for cid in cids):
                    continue
                groups[group] = [
                    int(ag[cid]["outcome"] == "correct") - int(bg[cid]["outcome"] == "correct")
                    for cid in cids
                ]
            vals = [mean(v) for v in groups.values()]
            interval = None
            if len(vals) >= 2:
                rng = random.Random(20261228)
                boot = sorted(mean(rng.choices(vals, k=len(vals))) for _ in range(2000))
                interval = [boot[49], boot[1949]]
            comparisons.append(
                {
                    "a": a["identity"],
                    "b": b["identity"],
                    "planned_groups": len(eligible),
                    "matched_complete_groups": len(vals),
                    "mean_group_difference": mean(vals) if vals else None,
                    "descriptive_group_bootstrap_95": interval,
                }
            )
    return {
        "schema": "potbot-semantic-comparison-v1",
        "contract": list(common),
        "runs": [
            {
                "identity": r["identity"],
                "target": r["target"],
                "profile": r["profile"],
                "modes": modes,
                "efficiency": {
                    key: _metric(g.get(key) for g in gs.values())
                    for key in ("elapsed_ms", "input_tokens", "output_tokens", "billed_microunits")
                },
                "ollama_deployment": r.get("ollama_deployment"),
                "device_vram": _device_summary(gs.values()),
            }
            for r, _, gs, modes in records
        ],
        "matched": comparisons,
        "advisory_only": True,
        "warning": "Finite authored groups, not population inference. Abstentions are not correct closed-label answers; missing groups excluded from matched descriptive differences. Generation requires independent review.",
    }


def calibration_gate(runs, minimum_class_accuracy, minimum_groups):
    """Complete held-out calibration only; operator thresholds, never router grants."""
    if (
        not 0 <= minimum_class_accuracy <= 1
        or type(minimum_groups) is not int
        or minimum_groups < 1
    ):
        raise ValueError("Invalid operator thresholds")
    result = []
    for manifest, report in runs:
        refs, grades = checked(manifest, report)
        if report["schema"] != CALIBRATION or report["split"] != "extended":
            raise ValueError("Use extended calibration runs, never generation or screen results")
        expected = {c.case_id: c for c in calibration_cases(report["tier"], "extended")}
        if digest(refs) != digest({cid: asdict(c) for cid, c in expected.items()}):
            raise ValueError("Calibration run differs from the frozen authored controls")
        for cid, grade in grades.items():
            if expected[cid].outcome(grade.get("adapted")) != grade["outcome"]:
                raise ValueError("Calibration result differs from retained adapted answer")
        classes = {
            r: {"planned": 0, "correct": 0, "abstained": 0, "unscored": 0} for r in RELATIONS
        }
        groups = {_group(r) for r in refs.values()}
        for cid, ref in refs.items():
            row = classes[ref["relation"]]
            row["planned"] += 1
            outcome = grades.get(cid, {}).get("outcome", "unscored")
            row["correct"] += int(outcome == "correct")
            row["abstained"] += int(outcome == "needs_review")
            row["unscored"] += int(outcome == "unscored")
        rates = [x["correct"] / x["planned"] if x["planned"] else 0 for x in classes.values()]
        passes = (
            len(grades) == len(refs)
            and len(groups) >= minimum_groups
            and min(rates) >= minimum_class_accuracy
        )
        result.append(
            {
                "identity": report["identity"],
                "target": report["target"],
                "tier": report["tier"],
                "profile": report["profile"],
                "classes": classes,
                "groups": len(groups),
                "worst_class_accuracy": min(rates),
                "passes_operator_screen": passes,
                "qualified": False,
            }
        )
    return {
        "schema": "potbot-evaluator-candidate-gate-v1",
        "thresholds": {
            "minimum_class_accuracy": minimum_class_accuracy,
            "minimum_groups": minimum_groups,
        },
        "candidates": result,
        "advisory_only": True,
        "warning": "Public authored controls, not independent reviewer certification. No routing permission.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--minimum-class-accuracy", type=float)
    parser.add_argument("--minimum-groups", type=int)
    args = parser.parse_args()
    if (args.minimum_class_accuracy is None) != (args.minimum_groups is None):
        parser.error("Provide both advisory calibration thresholds, or neither")
    runs = [(read(p / "manifest.json"), read(p / "report.json")) for p in args.runs]
    result = (
        compare(runs)
        if args.minimum_groups is None
        else calibration_gate(runs, args.minimum_class_accuracy, args.minimum_groups)
    )
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
