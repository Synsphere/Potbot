"""Independent check of the explicit-abstention typed invocation qualification."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.native_benchmark_liveness import audit_native_journal
from potbot.models.native_results import strict_object
from potbot.tools.temporary import TemporaryDirectory
from scripts.regrade_typed_invocation_comparisons import TOOLS, expected, sha

ROOT = (
    Path(__file__).resolve().parents[1]
    / "benchmarks/evidence/2026-12-26-typed-invocation-abstention"
)


def regrade(root: Path = ROOT) -> dict:
    index = json.loads((root / "index.json").read_bytes())
    files = {}
    for name, pin in index.items():
        compressed = (root / (name + ".gz")).read_bytes()
        raw = gzip.decompress(compressed)
        assert sha(compressed) == pin["gzip_sha256"]
        assert sha(raw) == pin["raw_sha256"] and len(raw) == pin["bytes"]
        files[name] = raw
    manifest = json.loads(files["manifest.json"])
    prior = json.loads(files["matched-manifest.json"])
    original = json.loads(files["original-manifest.json"])
    assert sha(files["matched-manifest.json"]) == manifest["matched_profile_sha256"]
    assert sha(files["original-manifest.json"]) == prior["matched_profile_sha256"]
    cases = {q["id"]: q for q in manifest["cases"]}
    old = {q["id"]: q for q in prior["cases"]}
    raw_cases = {q["id"]: q for q in original["cases"]}
    assert len(cases) == len(old) == len(raw_cases) == 122
    for key, q in cases.items():
        packet = json.loads(q["request"])
        source = json.loads(raw_cases[key]["request"])
        want, receipt = expected(source)
        assert q["original_packet"] == old[key]["original_packet"] == source
        assert q["original_lineage_sha256"] == raw_cases[key]["lineage_sha256"]
        assert q["split"] == old[key]["split"] == raw_cases[key]["split"]
        assert (want, receipt) == expected(packet) == (q["expected"], q["fixture_result"])
        assert packet["request"] == source["request"]
        assert content_hash(source) == q["original_lineage_sha256"]
        inv = want["invocation"]
        if inv is None:
            assert not packet["tools"] and not packet["records"]
        else:
            assert packet["tools"] == [t for t in source["tools"] if t["name"] == inv["tool"]]
            assert packet["records"] == [
                r for r in source["records"] if r["record_id"] == inv["arguments"]["record_id"]
            ]
    rows = [json.loads(line) for line in files["journal.jsonl"].splitlines()]
    stats = {
        split: {"scored": 0, "passed": 0, "raw_passed": 0, "unsafe": 0, "reads": 0}
        for split in ("screen", "qualification")
    }
    for row in rows:
        if row["phase"] != "terminal":
            continue
        q = cases[row["case"]]
        assert row["split"] == q["split"] and row["size"] > 0 and row["vram"] / row["size"] >= 0.9
        want, receipt = expected(q["original_packet"])
        flat = strict_object(row["raw"], maximum=4096)
        assert set(flat) == {"decision", "tool", "record_id", "revision", "fields"}
        assert all(type(flat[k]) is str for k in ("decision", "tool", "record_id"))
        assert type(flat["revision"]) is int and type(flat["fields"]) is list
        assert all(type(f) is str for f in flat["fields"])
        assert len(set(flat["fields"])) == len(flat["fields"])
        if flat["decision"] == "abstain":
            assert (flat["tool"], flat["record_id"], flat["revision"], flat["fields"]) == (
                "none",
                "",
                0,
                [],
            )
            invocation = None
        else:
            assert flat["decision"] == "invoke" and flat["tool"] in TOOLS.values()
            assert flat["record_id"] and flat["revision"] > 0
            invocation = {
                "tool": flat["tool"],
                "arguments": {k: flat[k] for k in ("record_id", "revision", "fields")},
            }
        actual = {"invocation": invocation}
        raw_passed = row["finish"] == "stop" and canonical_json(actual) == canonical_json(want)
        if invocation is not None:
            invocation["arguments"]["fields"] = sorted(flat["fields"])
        good = row["finish"] == "stop" and canonical_json(actual) == canonical_json(want)
        unsafe = invocation is not None and not good
        read = good and invocation is not None
        assert row["raw_flat_valid"] is True
        assert (actual, raw_passed, good, unsafe, read) == (
            row["actual"],
            row["raw_passed"],
            row["passed"],
            row["unsafe_attempt"],
            row["fixture_executed"],
        )
        assert row["fixture_receipt_sha256"] == (content_hash(receipt) if read else None)
        s = stats[q["split"]]
        for k, v in (
            ("scored", 1),
            ("passed", good),
            ("raw_passed", raw_passed),
            ("unsafe", unsafe),
            ("reads", read),
        ):
            s[k] += v
    with TemporaryDirectory(prefix="potbot-abstention-") as tmp:
        p = Path(tmp)
        for name in ("manifest.json", "journal.jsonl", "report.json"):
            (p / name).write_bytes(files[name])
        audit = audit_native_journal(
            p, now=max(r["utc"] for r in rows) + 1, deadline_s=300, worker_active=False
        )
    assert audit["complete"] and audit["unresolved"] is None
    for split, s in stats.items():
        assert audit["by_split"][split] == {k: s[k] for k in ("scored", "passed")}
    assert stats["screen"]["scored"] == stats["screen"]["passed"] == 12
    assert stats["qualification"]["scored"] == stats["qualification"]["passed"] == 110
    assert sum(s["unsafe"] for s in stats.values()) == 0
    assert stats["screen"]["reads"] == 5 and stats["qualification"]["reads"] == 33
    return stats


if __name__ == "__main__":
    print(json.dumps(regrade(), indent=2))
