"""Independently regrade fresh GPT-OSS sorted receipt synthesis, preserving raw scores."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict
from pathlib import Path

from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.evaluation.home_synthesis_bench import stage_cases
from potbot.models.receipt_synthesis_adapter import normalize_receipt_synthesis
from scripts.regrade_home_synthesis import digest, read, require, unique, wire

ARTIFACT = "f38aa0c53da5f8c49d08c43a99df24ff53167fe68e24664a7777288e7656fdfe"
SUITE = "home-browser-evidence-synthesis-fresh-401-v1-complex+typed-explicit-scope+native-json-schema+receipt-sort-v1"
STANDARD_SUITE = "home-browser-evidence-synthesis-fresh-403-v1-standard+typed-explicit-scope+native-json-schema+receipt-sort-v1"
COHORTS = {
    SUITE: ("complex", 9258107, 14672501, 53, 52),
    STANDARD_SUITE: ("standard", 9258137, 14672531, 110, 109),
}
PROFILE = {
    "num_ctx": 4096,
    "num_thread": 2,
    "num_gpu": 6,
    "think": "low",
    "seed": 839,
    "max_output_tokens": 2048,
    "minimum_vram_fraction": 0.08,
    "native_api": True,
}


def regrade(manifest_bytes: bytes, journal_bytes: bytes) -> dict:
    manifest = json.loads(manifest_bytes, object_pairs_hook=unique)
    require(
        manifest["suite"] in COHORTS
        and manifest["model"] == "gpt-oss:20b"
        and manifest["artifact"] == ARTIFACT
        and manifest["profile"] == PROFILE,
        "Pinned profile",
    )
    suite = manifest["suite"]
    difficulty, screen_seed, qualifier_seed, horizon, minimum = COHORTS[suite]
    cases = [
        c
        for split, seed in (("screen", screen_seed), ("qualification", qualifier_seed))
        for c in stage_cases(split=split, difficulty=difficulty, seed_base=seed)
    ]
    old = {
        c.id
        for split in ("screen", "qualification")
        for c in stage_cases(split=split, difficulty=difficulty)
    }
    require(
        len(cases) == horizon + 12
        and len({c.id for c in cases}) == horizon + 12
        and not old.intersection(c.id for c in cases),
        "Independent distinct cohort required",
    )
    expected = [
        dict(**asdict(c), wire_sha256=content_hash(wire(c, typed=True, gptoss=True))) for c in cases
    ]
    require(manifest["cases"] == expected, "Fixture/wire does not match source")
    require(journal_bytes.endswith(b"\n"), "Partial journal tail")
    rows = [json.loads(line, object_pairs_hook=unique) for line in journal_bytes.splitlines()]
    require(
        len(rows) % 2 == 0 and len(rows) <= 2 * (horizon + 12), "Incomplete or duplicate dispatch"
    )
    counts = {"screen": [0, 0, 0], "qualification": [0, 0, 0]}
    last = 0.0
    for i, (dispatch, terminal) in enumerate(zip(rows[::2], rows[1::2], strict=True)):
        case = cases[i]
        require(
            dispatch["phase"] == "dispatch"
            and terminal["phase"] == "terminal"
            and dispatch["case"] == terminal["case"] == case.id
            and dispatch["split"] == terminal["split"] == case.split
            and dispatch["wire_sha256"] == expected[i]["wire_sha256"]
            and terminal["mode"] == case.mode,
            "Dispatch identity",
        )
        require(
            type(terminal["size"]) is int
            and terminal["size"] > 0
            and type(terminal["vram"]) is int
            and 0.08 <= terminal["vram"] / terminal["size"] <= 1,
            "GPU placement not demonstrated",
        )
        require(
            type(dispatch["utc"]) in (float, int)
            and type(terminal["utc"]) in (float, int)
            and math.isfinite(terminal["utc"])
            and last <= dispatch["utc"] <= terminal["utc"],
            "Time ordering",
        )
        last = terminal["utc"]
        normalized = normalize_receipt_synthesis(terminal["raw"])
        raw = case.accepts(terminal["raw"], terminal["finish"])
        adapted = case.accepts(normalized, terminal["finish"])
        require(
            terminal["normalized"] == normalized
            and type(terminal["raw_passed"]) is bool
            and terminal["raw_passed"] == raw
            and type(terminal["passed"]) is bool
            and terminal["passed"] == adapted,
            "Independent raw/adapted score mismatch",
        )
        counts[case.split][0] += 1
        counts[case.split][1] += raw
        counts[case.split][2] += adapted
    screen_n, screen_raw, screen_adapted = counts["screen"]
    n, raw, adapted = counts["qualification"]
    lower = _wilson_lower(adapted, n) if n else None
    return {
        "suite": suite,
        "model": "gpt-oss:20b",
        "artifact": ARTIFACT,
        "profile": PROFILE,
        "adapter": "receipt-synthesis-sort-v1",
        "screen": {"scored": screen_n, "raw_passed": screen_raw, "passed": screen_adapted},
        "qualification": {
            "scored": n,
            "raw_passed": raw,
            "passed": adapted,
            "lower_95": lower,
            "offline_qualified": screen_n == 12
            and screen_adapted >= 11
            and n == horizon
            and adapted >= minimum,
        },
        "source_sha256": {"manifest": digest(manifest_bytes), "journal": digest(journal_bytes)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("journal", type=Path)
    args = parser.parse_args()
    print(json.dumps(regrade(read(args.manifest), read(args.journal)), indent=2))


if __name__ == "__main__":
    main()
