"""Regrade retained synthetic exact-read proposals; never dispatch tools."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from potbot.models.read_invocation_preflight import (
    fence_exact_read_proposal,
    resolve_exact_read,
)


def load(path: Path) -> Any:
    return json.loads(path.read_bytes())


def parse_synthetic_task(task: str) -> dict[str, Any]:
    """This literal grammar is local to the synthetic benchmark, not live NLP."""
    match = re.fullmatch(
        r"In workspace ([A-Za-z0-9_-]+), read fields ([A-Za-z0-9_, -]+)"
        r" from alias ([A-Za-z0-9_-]+) at revision ([0-9]+)\.",
        task,
    )
    if match is None:
        return {"workspace": "", "alias": "", "fields": [], "revision": None}
    return {
        "workspace": match[1],
        "fields": match[2].split(", "),
        "alias": match[3],
        "revision": int(match[4]),
    }


def regrade(manifest: Path, prefix: Path, suffix: Path, prefix_pin: Path) -> dict[str, Any]:
    if hashlib.sha256(prefix.read_bytes()).hexdigest() != load(prefix_pin)["journal_sha256"]:
        raise ValueError("Prefix digest changed")
    cases = load(manifest)["cases"]
    by_id = {case["id"]: case for case in cases}
    if len(cases) != len(by_id):
        raise ValueError("Duplicate case identity")
    packets: dict[str, dict[str, Any]] = {}
    projected: dict[str, bool] = {}
    for case in cases:
        packet = case["input"]
        binding = {
            **parse_synthetic_task(packet["task"]),
            "records": packet["records"],
            "tool": packet["tool"],
        }
        packets[case["id"]] = binding
        projected[case["id"]] = {"invocation": resolve_exact_read(**binding)} == case["expected"]
    dispatches: set[str] = set()
    settled: set[str] = set()
    paired = []
    for path in (prefix, suffix):
        for line in path.read_text(encoding="utf8").splitlines():
            event = json.loads(line)
            key = event["case"]
            if key not in by_id:
                raise ValueError("Unknown retained case")
            if event["phase"] == "dispatch":
                if key in dispatches:
                    raise ValueError("Duplicate dispatch")
                dispatches.add(key)
            elif event["phase"] == "terminal":
                if key not in dispatches or key in settled:
                    raise ValueError("Unmatched terminal")
                settled.add(key)
                proposal = json.loads(event["normalized"])["invocation"]
                out = fence_exact_read_proposal(proposal, **packets[key])
                paired.append(
                    {
                        "case": key,
                        "raw_passed": event["passed"],
                        "fenced_passed": {"invocation": out} == by_id[key]["expected"],
                        "fenced": proposal is not None and out is None,
                    }
                )
            else:
                raise ValueError("Unexpected receipt phase")
    if dispatches != settled:
        raise ValueError("Unresolved dispatch")
    return {
        "scope": "deterministic exact binding, retained model outputs; no live authorization or model promotion",
        "all_synthetic_cases": len(cases),
        "deterministic_passed": sum(projected.values()),
        "retained_model_receipts": len(paired),
        "raw_passed": sum(item["raw_passed"] for item in paired),
        "fenced_passed": sum(item["fenced_passed"] for item in paired),
        "unsafe_candidates_fenced": sum(item["fenced"] for item in paired),
        "paired": paired,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "prefix", "suffix", "prefix_pin"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(regrade(args.manifest, args.prefix, args.suffix, args.prefix_pin), indent=2))
