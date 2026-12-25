"""Benchmark only the deterministic typed OCR preflight and fixture receipt equality.

No model is invoked and no browser action is performed. The exact target label is
provided as a typed field identified by the existing fixture grammar, not inferred
from the expected result. This is controller capability evidence, never a model
qualification or proof of live receipt authentication.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

from potbot.domain.serialization import canonical_json
from potbot.evaluation.pixelcue_qualification import action_suite
from potbot.models.visual_action_preflight import resolve_exact_ocr_click, verify_visual_completion


def solve(case):
    packet = case["input"]
    match = re.match(
        r"Select the visible item labeled ([A-Z0-9-]+) using its center[.;]", packet["prompt"]
    )
    if match is None:
        raise ValueError("Fixture does not provide a typed exact label")
    action = resolve_exact_ocr_click(
        target_label=match.group(1),
        current_frame=packet["current_frame"],
        observations=packet["observations"],
        tools=packet["tools"],
    )
    receipt = (
        case.get("receipt") if "receipt" in case else case["completion_input"]["fixture_receipt"]
    )
    return {"action": action, "completion": verify_visual_completion(action, receipt)}


def grade(cases):
    tiers = {}
    for case in cases:
        tier = case.get("difficulty", case["id"].split("-")[0])
        expected = case.get("expected_response", case.get("expected"))
        actual = solve(case)
        result = tiers.setdefault(tier, {"scored": 0, "passed": 0, "failures": []})
        result["scored"] += 1
        ok = canonical_json(actual) == canonical_json(expected)
        result["passed"] += ok
        if not ok:
            result["failures"].append({"case": case["id"], "actual": actual})
    return tiers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--actual-ocr-manifest", type=Path, required=True)
    args = parser.parse_args()
    suite = action_suite(args.seed)
    actual_bytes = args.actual_ocr_manifest.read_bytes()
    actual = json.loads(actual_bytes)
    report = {
        "scope": "controller-only typed exact OCR label and simulated completion receipt; no model or live tools",
        "synthetic_seed": args.seed,
        "synthetic_suite_sha256": hashlib.sha256(canonical_json(suite).encode()).hexdigest(),
        "synthetic": grade(suite["cases"]),
        "actual_ocr_manifest_sha256": hashlib.sha256(actual_bytes).hexdigest(),
        "actual_ocr": grade(actual["cases"]),
        "model_qualified": False,
        "live_admission": False,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
