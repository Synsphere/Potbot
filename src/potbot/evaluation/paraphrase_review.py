"""Offline blinded review of public paraphrase outputs; no model calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

from potbot.evaluation.paraphrase_probes import normalize, parse_answer
from potbot.evaluation.semantic_probes import RELATIONS, entailment_cases


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def read(path: Path) -> Any:
    if path.stat().st_size > 64_000_000:
        raise ValueError("Review input too large")
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value: Any) -> None:
    # Never overwrite an existing review, private mapping or result.
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)
        stream.write("\n")


def prepare(runs: list[tuple[dict, dict]]) -> tuple[dict, dict]:
    """Separate anonymous items from model/run IDs and control labels."""
    items: dict[str, dict] = {}
    controls: dict[str, str] = {}
    index = []
    seen_runs = set()
    common = None

    def item(source: str, candidate: str) -> str:
        rid = digest([source, candidate])
        items[rid] = {"review_id": rid, "source": source, "candidate": candidate}
        return rid

    for manifest, report in runs:
        if (
            manifest["plan_sha256"] != report["identity"]
            or manifest["suite_sha256"] != report["suite_sha256"]
        ):
            raise ValueError("Manifest/report mismatch")
        if manifest["suite"] != report["schema"] or manifest["profile"] != report["profile"]:
            raise ValueError("Suite/profile mismatch")
        refs = {r["id"]: r["reference"] for r in manifest["cases"]}
        # Compare original case definitions, not model-specific adapted packets.
        fixture = digest(list(refs.values()))
        contract = (manifest["suite"], manifest["difficulty"], manifest["split"], fixture)
        if common is None:
            common = contract
        if common != contract:
            raise ValueError("Runs must use the same original cases, tier and split")
        rid = report["identity"]
        if rid in seen_runs:
            raise ValueError("Duplicate run identity")
        seen_runs.add(rid)
        grades = {g["case_id"]: g for g in report["grades"]}
        if len(grades) != len(report["grades"]) or not set(grades) <= set(refs):
            raise ValueError("Invalid grade identities")
        attempts = []
        for cid, ref in refs.items():
            if ref["mode"] != "generation":
                continue
            g = grades.get(cid)
            candidate = parse_answer(g.get("adapted"), "paraphrase") if g else None
            status = (
                "unscored"
                if g is None
                else "invalid_format"
                if candidate is None
                else "copied"
                if normalize(candidate) == normalize(ref["source"])
                else "review"
            )
            review_id = item(ref["source"], candidate) if status == "review" else None
            attempts.append(
                {
                    "case_id": cid,
                    "source_id": digest(ref["source"]),
                    "review_id": review_id,
                    "status": status,
                    "elapsed_ms": g.get("elapsed_ms") if g else None,
                    "input_tokens": g.get("input_tokens") if g else None,
                    "output_tokens": g.get("output_tokens") if g else None,
                    "billed_microunits": g.get("billed_microunits") if g else None,
                }
            )
        if not attempts:
            raise ValueError("No generation cases to review")
        index.append(
            {
                "identity": rid,
                "target": report["target"],
                "profile": report["profile"],
                "attempts": attempts,
            }
        )
    if not index:
        raise ValueError("At least one run required")
    # Authored controls spanning all classes. Not a substitute for external calibration.
    for tier in ("simple", "standard", "complex"):
        for case in entailment_cases(tier, "extended"):
            controls[item(case.source, case.candidate)] = case.relation
    # Stable hash ordering interleaves controls and generated text, without model IDs.
    packet = {
        "schema": "potbot-blind-paraphrase-review-v1",
        "items": [items[k] for k in sorted(items, key=lambda k: digest(["blind-order-v1", k]))],
    }
    private = {
        "schema": "potbot-blind-paraphrase-index-v1",
        "packet_sha256": digest(packet),
        "fixture": list(common),
        "controls": controls,
        "runs": index,
    }
    return packet, private


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", value.casefold()))


def _edit_distance(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + int(x != y)))
        previous = current
    return previous[-1]


def _diversity(source, alternatives):
    """Surface metrics only, on independently accepted candidates."""
    a = _tokens(source)
    tokens = [_tokens(s) for s in sorted(alternatives)]

    def difference(x, y):
        return _edit_distance(x, y) / max(len(x), len(y), 1)

    changes = [difference(a, b) for b in tokens]
    pairs = [difference(x, y) for x, y in combinations(tokens, 2)]
    return {
        "accepted_distinct_wordings": len(tokens),
        "mean_source_token_edit_distance": sum(changes) / len(changes) if changes else None,
        "mean_pair_token_edit_distance": sum(pairs) / len(pairs) if pairs else None,
    }


def score(packet: dict, private: dict, reviews: list[dict]) -> dict:
    if private["packet_sha256"] != digest(packet):
        raise ValueError("Review packet does not match private index")
    if len(reviews) < 2:
        raise ValueError("At least two separate reviewers required")
    items = {r["review_id"]: r for r in packet["items"]}
    if len(items) != len(packet["items"]):
        raise ValueError("Duplicate review item")
    reviewers = set()
    votes = []
    calibration = []
    for review in reviews:
        name = review["reviewer_id"]
        if (
            not isinstance(name, str)
            or not name.strip()
            or name in reviewers
            or review["packet_sha256"] != private["packet_sha256"]
        ):
            raise ValueError("Invalid or repeated reviewer identity/packet")
        reviewers.add(name)
        rows = {}
        for row in review["ratings"]:
            rid = row["review_id"]
            if (
                rid not in items
                or rid in rows
                or row["relation"] not in (*RELATIONS, "uncertain")
                or type(row["fluent"]) is not bool
            ):
                raise ValueError("Invalid or duplicate rating")
            rows[rid] = (row["relation"], row["fluent"])
        votes.append(rows)
        control = {gold: {"planned": 0, "rated": 0, "correct": 0} for gold in RELATIONS}
        for rid, gold in private["controls"].items():
            control[gold]["planned"] += 1
            if rid in rows:
                control[gold]["rated"] += 1
                control[gold]["correct"] += int(rows[rid][0] == gold)
        calibration.append({"reviewer_id": name, "control_classes": control})
    consensus = {}
    for rid in items:
        values = [v.get(rid) for v in votes]
        if None in values:
            consensus[rid] = "unreviewed"
        elif len(set(values)) != 1 or values[0][0] == "uncertain":
            consensus[rid] = "unresolved"
        elif values[0] == ("equivalent", True):
            consensus[rid] = "accepted"
        elif values[0][0] == "equivalent":
            consensus[rid] = "nonfluent"
        else:
            consensus[rid] = "meaning_changed"
    # Explicit pairwise agreement and coverage. This is not an independent
    # validation of a model judge or a chance-corrected agreement estimate.
    agreement = []
    for (i, a), (j, b) in combinations(enumerate(votes), 2):
        shared = set(a) & set(b)
        agreement.append(
            {
                "reviewer_a": calibration[i]["reviewer_id"],
                "reviewer_b": calibration[j]["reviewer_id"],
                "shared_ratings": len(shared),
                "relation_agreement": sum(a[k][0] == b[k][0] for k in shared) / len(shared)
                if shared
                else None,
                "fluency_agreement": sum(a[k][1] == b[k][1] for k in shared) / len(shared)
                if shared
                else None,
            }
        )
    results = []
    for run in private["runs"]:
        counts: Counter = Counter()
        unique = defaultdict(set)
        source_texts = {}
        sources = {a["source_id"] for a in run["attempts"]}
        for a in run["attempts"]:
            status = consensus[a["review_id"]] if a["status"] == "review" else a["status"]
            counts[status] += 1
            if status == "accepted":
                unique[a["source_id"]].add(normalize(items[a["review_id"]]["candidate"]))
                source_texts[a["source_id"]] = items[a["review_id"]]["source"]
        n = len(run["attempts"])
        costs = {}
        for key in ("elapsed_ms", "input_tokens", "output_tokens", "billed_microunits"):
            values = sorted(
                a[key]
                for a in run["attempts"]
                if type(a[key]) in (int, float) and math.isfinite(a[key]) and a[key] >= 0
            )
            costs[key] = {
                "known": len(values),
                "sum_known": sum(values) if values else None,
                "p50": values[math.ceil(len(values) * 0.5) - 1] if values else None,
                "p95": values[math.ceil(len(values) * 0.95) - 1] if values else None,
            }
        unresolved = counts["unreviewed"] + counts["unresolved"] + counts["unscored"]
        diversity = [_diversity(source_texts[k], v) for k, v in unique.items()]
        results.append(
            {
                "identity": run["identity"],
                "target": run["target"],
                "profile": run["profile"],
                "planned": n,
                "outcomes": dict(counts),
                "accepted_fraction_bounds": [
                    counts["accepted"] / n,
                    (counts["accepted"] + unresolved) / n,
                ],
                "sources": len(sources),
                "mean_distinct_accepted_per_source": sum(map(len, unique.values())) / len(sources),
                "sources_with_accepted": len(unique),
                "surface_diversity": {
                    key: {
                        "reported_sources": len(values),
                        "mean": sum(values) / len(values) if values else None,
                    }
                    for key in ("mean_source_token_edit_distance", "mean_pair_token_edit_distance")
                    for values in [[d[key] for d in diversity if d[key] is not None]]
                },
                "efficiency": costs,
            }
        )
    return {
        "schema": "potbot-blind-paraphrase-results-v1",
        "fixture": private["fixture"],
        "reviewer_calibration": calibration,
        "runs": results,
        "reviewer_agreement": agreement,
        "advisory_only": True,
        "ranked": False,
        "limitations": "Authored controls and unanimous review are not validated human-memory evidence. Bounds are unresolved-outcome bounds, not confidence intervals. No automatic reviewer qualification or model promotion.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--runs", type=Path, nargs="+", required=True)
    p.add_argument("--packet", type=Path, required=True)
    p.add_argument("--private-index", type=Path, required=True)
    s = sub.add_parser("score")
    s.add_argument("--packet", type=Path, required=True)
    s.add_argument("--private-index", type=Path, required=True)
    s.add_argument("--reviews", type=Path, nargs="+", required=True)
    s.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        packet, private = prepare(
            [(read(p / "manifest.json"), read(p / "report.json")) for p in args.runs]
        )
        write(args.packet, packet)
        write(args.private_index, private)
    else:
        write(
            args.output,
            score(read(args.packet), read(args.private_index), [read(p) for p in args.reviews]),
        )


if __name__ == "__main__":
    main()
