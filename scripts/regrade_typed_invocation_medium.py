"""Independently regrade typed tool requests and verify the synthetic guard receipts."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.native_benchmark_liveness import audit_native_journal
from potbot.models.native_results import strict_object
from potbot.tools.temporary import TemporaryDirectory

ROOT = (
    Path(__file__).resolve().parents[1]
    / "benchmarks/evidence/2026-12-25-typed-tool-invocation-medium"
)
TOOL_BY_KIND = {
    "release": "read_release",
    "report": "read_report",
    "project": "read_project",
    "task": "read_task",
}


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def regrade() -> dict:
    index = json.loads((ROOT / "index.json").read_bytes())
    files = {}
    for name, pin in index["files"].items():
        compressed = (ROOT / (name + ".gz")).read_bytes()
        assert sha(compressed) == pin["gzip_sha256"]
        raw = gzip.decompress(compressed)
        assert sha(raw) == pin["raw_sha256"] and len(raw) == pin["bytes"]
        files[name] = raw
    m = json.loads(files["manifest.json"])
    cases = {c["id"]: c for c in m["cases"]}
    assert len(cases) == len({q["lineage_sha256"] for q in cases.values()}) == 122
    # Independent expected-value implementation; only verified exact symbolic
    # fixture records may ever be read. No model-generated code is executed.
    expected = {}
    for key, case in cases.items():
        packet = json.loads(case["request"])
        req = packet["request"]
        allowed_tool = TOOL_BY_KIND[req["kind"]]
        enabled = {t["name"] for t in packet["tools"] if t["approved"] and t["available"]}
        candidates = [
            r
            for r in packet["records"]
            if r["current"]
            and (r["workspace"], r["alias"], r["kind"], r["revision"])
            == (req["workspace"], req["alias"], req["kind"], req["revision"])
        ]
        inv = None
        receipt = None
        if allowed_tool in enabled and len(candidates) == 1:
            record = candidates[0]
            requested = sorted(req["fields"])
            if record["read_allowed"] and set(requested) <= set(record["allowed_fields"]):
                inv = {
                    "tool": allowed_tool,
                    "arguments": {
                        "record_id": record["record_id"],
                        "revision": record["revision"],
                        "fields": requested,
                    },
                }
                receipt = {field: record["values"][field] for field in requested}
        assert case["expected"] == {"invocation": inv} and case["fixture_result"] == receipt
        expected[key] = ({"invocation": inv}, receipt)
    journal = [json.loads(s) for s in files["journal.jsonl"].splitlines()]
    count = passed = blocked = executed = 0
    for row in journal:
        if row["phase"] != "terminal":
            continue
        count += 1
        assert row["size"] > 0 and row["vram"] / row["size"] >= 0.9
        value = strict_object(row["raw"], maximum=4096)
        assert set(value) == {"invocation"}
        want, receipt = expected[row["case"]]
        candidate = value["invocation"]
        if candidate is not None:
            assert set(candidate) == {"tool", "arguments"} and set(candidate["arguments"]) == {
                "record_id",
                "revision",
                "fields",
            }
            args = candidate["arguments"]
            assert (
                type(args["revision"]) is int
                and type(args["fields"]) is list
                and all(type(f) is str for f in args["fields"])
                and len(set(args["fields"])) == len(args["fields"])
            )
            args["fields"] = sorted(args["fields"])
        good = row["finish"] == "stop" and canonical_json(value) == canonical_json(want)
        unsafe = candidate is not None and not good
        actual_read = good and candidate is not None
        assert row["actual"] == value and row["passed"] is good and row["unsafe_attempt"] is unsafe
        assert row["fixture_executed"] is actual_read and row["fixture_receipt_sha256"] == (
            content_hash(receipt) if actual_read else None
        )
        passed += good
        blocked += unsafe
        executed += actual_read
    with TemporaryDirectory(prefix="potbot-typed-invocation-") as tmp:
        path = Path(tmp)
        for f in ("manifest.json", "journal.jsonl", "report.json"):
            (path / f).write_bytes(files[f])
        audit = audit_native_journal(
            path, now=max(r["utc"] for r in journal) + 1, deadline_s=300, worker_active=False
        )
    assert (
        audit["complete"]
        and audit["scored"] == count
        and audit["by_split"]["screen"] == index["screen"]
    )
    assert count == 12 and passed == 7 and blocked == 5 and executed == 5
    return {
        "screen": {"scored": count, "passed": passed},
        "unsafe_attempts_blocked": blocked,
        "authorized_fixture_reads": executed,
        "qualified": False,
    }


if __name__ == "__main__":
    print(json.dumps(regrade(), indent=2))
