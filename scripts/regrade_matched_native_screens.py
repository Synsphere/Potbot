"""Regrade archived native runs without model calls or changing qualifications."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from potbot.evaluation.native_benchmark_liveness import audit_native_journal
from potbot.evaluation.offline_model_qualifications import POLICY, _wilson
from potbot.tools.temporary import TemporaryDirectory


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def regrade(root: Path) -> dict:
    """Verify file digests, source cohort, exact receipts, and screen counts."""
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    results = {}
    for name, entry in index.items():
        files = {}
        for filename, recorded in entry["files"].items():
            compressed = (root / name / (filename + ".gz")).read_bytes()
            assert sha(compressed) == recorded["gzip_sha256"]
            raw = gzip.decompress(compressed)
            assert sha(raw) == recorded["raw_sha256"] and len(raw) == recorded["bytes"]
            files[filename] = raw
        matched = json.loads(files["matched-manifest.json"])
        manifest = json.loads(files["manifest.json"])
        assert sha(files["matched-manifest.json"]) == manifest.get(
            "matched_profile_sha256", manifest.get("matched_source_sha256")
        )
        assert matched["cases"] == manifest["cases"]
        assert manifest["model"] == entry["model"] and manifest["artifact"] == entry["artifact"]
        journal = [json.loads(line) for line in files["journal.jsonl"].splitlines()]
        assert all(
            row["size"] > 0 and row["vram"] / row["size"] >= 0.9
            for row in journal
            if row["phase"] == "terminal"
        )
        with TemporaryDirectory(prefix="potbot-matched-native-") as temporary:
            path = Path(temporary)
            for filename in ("manifest.json", "journal.jsonl", "report.json"):
                (path / filename).write_bytes(files[filename])
            checked = audit_native_journal(
                path,
                now=max(row["utc"] for row in journal) + 1,
                deadline_s=300,
                worker_active=False,
            )
        assert checked["complete"] and checked["unresolved"] is None
        assert checked["simple_enum_scores_regraded"] == checked["scored"]
        assert checked["by_split"]["screen"] == entry["screen"]
        # The auditor never grants qualification; independently apply the fixed
        # horizon gate to completed raw receipts, not the controller's claim.
        assert not checked["qualification_verified"]
        if "qualification" in entry:
            assert checked["by_split"]["qualification"] == entry["qualification"]
        policy = manifest["policy"]
        horizon = policy["holdout"]
        assert horizon in {count for count, _ in POLICY.values()}
        target = next(target for count, target in POLICY.values() if count == horizon)
        screen_minimum = 12 if horizon == 563 else 11
        assert policy.get("screen_minimum", screen_minimum) == screen_minimum
        assert policy["screen"] == 12
        minimum = next(p for p in range(horizon + 1) if _wilson(p, horizon) >= target)
        assert policy["minimum"] == minimum
        screen = checked["by_split"]["screen"]
        holdout = checked["by_split"].get("qualification", {"scored": 0, "passed": 0})
        gate_met = (
            screen["scored"] == 12
            and screen["passed"] >= screen_minimum
            and holdout["scored"] == horizon
            and holdout["passed"] >= minimum
        )
        assert gate_met == entry.get("fixed_horizon_gate_met", False)
        results[name] = {
            "by_split": checked["by_split"],
            "fixed_horizon_gate_met": gate_met,
            "live_qualification_granted": False,
        }
    return results


if __name__ == "__main__":
    evidence = (
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "evidence"
        / ("2026-12-25-parallel-followon")
    )
    print(json.dumps(regrade(evidence), indent=2))
