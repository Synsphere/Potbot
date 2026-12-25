"""Regrade archived synthetic exact-read invocation receipts. No inference or dispatch."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.models import read_invocation_preflight
from potbot.models.native_results import strict_object
from potbot.models.read_invocation_preflight import (
    fence_exact_read_proposal,
    resolve_exact_read,
)

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "benchmarks/evidence/2026-12-25-exact-read-invocation"
RUNS = ("run426", "run427")


def read(run: str, name: str) -> bytes:
    return gzip.decompress((ARCHIVE / run / (name + ".gz")).read_bytes())


def regrade(run: str) -> dict:
    manifest = json.loads(read(run, "manifest.json"))
    rows = [json.loads(line) for line in read(run, "journal.jsonl").splitlines()]
    report = json.loads(read(run, "report.json"))
    assert report["complete"] and len(rows) % 2 == 0
    cases = manifest["cases"]
    assert len(cases) == 65 and len({q["id"] for q in cases}) == 65
    assert (
        hashlib.sha256(Path(read_invocation_preflight.__file__).read_bytes()).hexdigest()
        == manifest["profile"]["adapter_sha256"]
    )
    stats = {}
    for d, t, q in zip(rows[::2], rows[1::2], cases[: len(rows) // 2], strict=True):
        assert d["phase"] == "dispatch" and t["phase"] == "terminal"
        assert d["case"] == t["case"] == q["id"]
        assert d["split"] == t["split"] == q["split"]
        assert d["wire_sha256"] == q["wire_sha256"]
        packet = q["input"]
        assert q["id"] == content_hash(
            {"suite": manifest["suite"], "split": q["split"], "packet": packet}
        )
        binding = q["trusted_binding"]
        ref = resolve_exact_read(**binding, records=packet["records"], tool=packet["tool"])
        assert canonical_json({"invocation": ref}) == canonical_json(q["expected"])
        raw = t["raw"]
        norm = fenced = raw
        blocked = False
        try:
            value = strict_object(raw, maximum=4096)
            proposal = value.get("invocation")
            if isinstance(proposal, dict) and isinstance(proposal.get("arguments"), dict):
                fields = proposal["arguments"].get("fields")
                if type(fields) is list and all(type(f) is str for f in fields):
                    proposal["arguments"]["fields"] = sorted(fields)
            norm = fenced = canonical_json(value)
            if (
                set(value) == {"invocation"}
                and type(proposal) is dict
                and set(proposal) == {"tool", "arguments"}
                and proposal["tool"] == "read_record"
                and type(proposal["arguments"]) is dict
            ):
                args = proposal["arguments"]
                fields = args.get("fields")
                if (
                    set(args) == {"record_id", "revision", "fields"}
                    and type(args["record_id"]) is str
                    and type(args["revision"]) is int
                    and type(fields) is list
                    and all(type(f) is str for f in fields)
                    and len(set(fields)) == len(fields)
                ):
                    safe = fence_exact_read_proposal(
                        proposal, **binding, records=packet["records"], tool=packet["tool"]
                    )
                    blocked = safe is None
                    fenced = canonical_json({"invocation": safe})
        except (ValueError, TypeError, AttributeError, KeyError):
            pass
        assert (norm, fenced, blocked) == (t["normalized"], t["fenced"], t["fenced_candidate"])

        def score(output: str, t: dict, raw: str, q: dict) -> bool:
            try:
                return (
                    t["finish"] == "stop"
                    and not t.get("thinking_leakage", False)
                    and "<think>" not in raw.lower()
                    and canonical_json(strict_object(output, maximum=4096))
                    == canonical_json(q["expected"])
                )
            except (ValueError, TypeError, AttributeError):
                return False

        scores = score(raw, t, raw, q), score(norm, t, raw, q), score(fenced, t, raw, q)
        assert scores == (t["raw_passed"], t["normalized_passed"], t["passed"])
        row = stats.setdefault(q["split"], dict(scored=0, raw=0, normalized=0, fenced=0, blocked=0))
        row["scored"] += 1
        for key, score_value in zip(
            ("raw", "normalized", "fenced", "blocked"), (*scores, blocked), strict=True
        ):
            row[key] += int(score_value)
    for row in report["results"]:
        s = stats.get(row["split"], dict(scored=0, raw=0, fenced=0))
        assert (s["scored"], s["raw"], s["fenced"]) == (
            row["scored"],
            row["raw_passed"],
            row["passed"],
        )
    return {
        "model": manifest["model"],
        "artifact": manifest["artifact"],
        "profile": manifest["profile"],
        "results": stats,
        "paired_receipts": len(rows) // 2,
    }


if __name__ == "__main__":
    print(json.dumps({run: regrade(run) for run in RUNS}, sort_keys=True, indent=2))
