"""Closed finite-answer critic development controls only; never a production role policy."""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

VERSION = "potbot-home-critic-closed-dev-v1"
SEED = 202612281601
PROMPT_ADDENDUM = (
    "Determine the full requested answer independently from frozen evidence before evaluating "
    "each branch. Eligibility and a true record are not sufficient when the task asks for the "
    "optimum. Compare all qualifying records, including those not proposed. Keep a branch "
    "only when its record and values answer the entire task; keep none if the correct answer "
    "is absent. For tallies, count each label from zero, check the sum against the observation "
    "count, and compare the result to each proposed record. Do not derive counts from the "
    "hypothesis. Copy each node_id once. One brief factual rationale per branch; use empty "
    "issues/tests when none are needed. Do not claim external verification."
)


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def closed_keep(case: dict[str, Any]) -> list[str]:
    """Offline gold for explicitly tagged finite-answer development cases only."""
    if case.get("scope") != VERSION or case.get("kind") not in {"minimum_cost", "counts"}:
        raise ValueError("Not a closed finite-answer development case; no generic critic rule")
    e = case["facts"]["evidence"][0]
    if case["kind"] == "minimum_cost":
        fields = ("capacity", "cost")
        eligible = [r for r in e["records"] if r["capacity"] >= e["minimum_capacity"]]
        if not eligible:
            raise ValueError("Fixture needs a unique eligible winner")
        best = min(r["cost"] for r in eligible)
        winners = [r for r in eligible if r["cost"] == best]
    else:
        fields = ("amber", "azure")
        counts = {k: e["observations"].count(k) for k in fields}
        if sum(counts.values()) != len(e["observations"]):
            raise ValueError("Unexpected observation label")
        winners = [r for r in e["proposed_tallies"] if all(r[k] == counts[k] for k in fields)]
    if len(winners) != 1:
        raise ValueError("Fixture needs a unique exact answer")
    w = winners[0]
    return [
        b["node_id"]
        for b in case["branch_reference"]
        if b["record"] == w["id"] and b["values"] == [w[k] for k in fields]
    ]


def documents() -> tuple[dict[str, Any], dict[str, Any]]:
    rng = random.Random(SEED)
    rows, gold = [], []
    presentations = ((0,), (1,), (0, 2), (2, 0), (1, 2), (0, 1))
    for kind in ("minimum_cost", "counts"):
        for _i, chosen in enumerate(presentations):
            ids = [
                f"R{rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{n:02}"
                for n in rng.sample(range(10, 98), 3)
            ]
            if kind == "minimum_cost":
                cap, cost = rng.randint(15, 35), rng.randint(40, 80)
                records = [
                    dict(id=ids[0], capacity=cap + 2, cost=cost),
                    dict(id=ids[1], capacity=cap - 1, cost=cost - 7),
                    dict(id=ids[2], capacity=cap + 3, cost=cost + 9),
                ]
                fields = ("capacity", "cost")
                task = f"Select the lowest-cost equipment plan with capacity of at least {cap} from the frozen records."
                evidence = {"records": rng.sample(records, 3), "minimum_capacity": cap}
            else:
                a, b = rng.randint(4, 9), rng.randint(2, 3)
                observations = ["amber"] * a + ["azure"] * b
                rng.shuffle(observations)
                fields = ("amber", "azure")
                records = [
                    dict(id=ids[0], amber=a, azure=b),
                    dict(id=ids[1], amber=a + 1, azure=b - 1),
                    dict(id=ids[2], amber=b, azure=a),
                ]
                task = "Select the proposed archive tally that exactly matches the frozen amber and azure observations."
                evidence = {
                    "observations": observations,
                    "proposed_tallies": rng.sample(records, 3),
                }
            facts = {
                "task": task,
                "constraints": [
                    "Keep a branch only if its record satisfies the entire task; prune or reject contradictory branches. Give a short reason for each."
                ],
                "evidence": [evidence],
            }
            branches, branch_refs = [], []
            for j, k in enumerate(chosen, 1):
                r = records[k]
                node = f"hypothesis-{j}"
                branches.append(
                    {
                        "node_id": node,
                        "hypothesis": f"Record {r['id']} is supported with {fields[0]} {r[fields[0]]} and {fields[1]} {r[fields[1]]}.",
                        "assumptions": [],
                        "questions": [],
                    }
                )
                branch_refs.append(
                    {"node_id": node, "record": r["id"], "values": [r[x] for x in fields]}
                )
            cid = digest(facts)
            case = {"scope": VERSION, "kind": kind, "facts": facts, "branch_reference": branch_refs}
            rows.append(
                {
                    "case_id": cid,
                    "facts": facts,
                    "context": {
                        "branches": branches,
                        "stage_outputs": [
                            digest(
                                {
                                    "hypotheses": [
                                        {k: v for k, v in b.items() if k != "node_id"}
                                        for b in branches
                                    ]
                                }
                            )
                        ],
                    },
                }
            )
            gold.append(
                {
                    "case_id": cid,
                    "kind": kind,
                    "expected_keep": closed_keep(case),
                    "oracle_case": case,
                }
            )
    assert len({r["case_id"] for r in rows}) == 12
    return {"schema": VERSION + "/inference", "seed": SEED, "cases": rows}, {
        "schema": VERSION + "/gold",
        "qualification_eligible": False,
        "cases": gold,
    }
