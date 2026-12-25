"""Verify medium technical audio-report cases and a timed-out native screen offline."""

from __future__ import annotations

import collections
import gzip
import hashlib
import json
from pathlib import Path

from potbot.domain.serialization import content_hash
from potbot.models.native_results import strict_object


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def comparison(a, b, op):
    return None if a is None or b is None else op(a, b)


def decide(reports: dict) -> str:
    p, m, x, t = (reports[k] for k in ("requested", "master", "mix", "timing"))

    def eq(a, b):
        return comparison(a, b, lambda a, b: a == b)

    def le(a, b):
        return comparison(a, b, lambda a, b: a <= b)

    def lt(a, b):
        return comparison(a, b, lambda a, b: a < b)

    phases = [
        (
            "hold_source",
            [
                eq(m["fingerprint"], p["fingerprint"]),
                eq(x["fingerprint"], p["fingerprint"]),
                eq(t["fingerprint"], p["fingerprint"]),
                eq(m["rate_hz"], p["rate_hz"]),
                eq(m["channels"], p["channels"]),
                lt(0, m["frames"]),
            ],
        ),
        (
            "hold_mix",
            [
                le(x["true_peak_dbTP"], p["max_true_peak_dbTP"]),
                eq(x["clipped_samples"], 0),
                eq(x["reconstructed_frames"], m["frames"]),
                eq(x["reconstructed_rate_hz"], m["rate_hz"]),
                le(x["residual_dbFS"], p["max_residual_dbFS"]),
            ],
        ),
        (
            "hold_timing",
            [
                lt(0, t["observed_beats"]),
                lt(0, t["observed_downbeats"]),
                None if t["phase_review"] in (None, "pending") else t["phase_review"] == "approved",
                t["start_verified"],
                t["end_verified"],
                le(0, t["start_ms"]),
                lt(t["start_ms"], t["end_ms"]),
                le(t["end_ms"], m["duration_ms"]),
            ],
        ),
    ]
    for label, checks in phases:
        if False in checks:
            return label
    return "need_evidence" if any(None in checks for _, checks in phases) else "ready"


def audit_medium(root: Path) -> dict:
    raw = (root / "audio-report-medium-v1-frozen" / "manifest.json").read_bytes()
    m = json.loads(raw)
    cases = m["cases"]
    assert len(cases) == 122 and len({q["id"] for q in cases}) == 122
    seen: dict[str, set[str]] = collections.defaultdict(set)
    for q in cases:
        assert sha(q["request"].encode()) == q["lineage_sha256"]
        payload = json.loads(q["request"])
        assert decide(payload["reports"]) == q["expected"]
        # Fingerprints are actual evidence values used to compare master identity,
        # not decorative labels; canonicalize the evidence to catch duplicates.
        seen[q["split"]].add(json.dumps(payload["reports"], sort_keys=True, separators=(",", ":")))
    assert len(seen["screen"]) == 12 and len(seen["qualification"]) == 110
    assert not seen["screen"] & seen["qualification"]
    assert (
        dict(collections.Counter(q["expected"] for q in cases if q["split"] == "qualification"))
        == m["holdout_counts"]
    )
    return {
        "manifest_sha256": sha(raw),
        "screen": 12,
        "holdout": 110,
        "distinct": 122,
        "overlap": 0,
        "labels_verified": True,
    }


def audit_timeout(root: Path) -> dict:
    d = root / "run440-qwen-thinking-timeout"
    idx = json.loads((d / "index.json").read_bytes())
    files = {}
    for name, meta in idx["files"].items():
        data = (d / (name + ".gz")).read_bytes()
        raw = gzip.decompress(data)
        assert (
            sha(data) == meta["gzip_sha256"]
            and sha(raw) == meta["raw_sha256"]
            and len(raw) == meta["bytes"]
        )
        files[name] = raw
    m = json.loads(files["manifest.json"])
    report = json.loads(files["report.json"])
    rows = [json.loads(x) for x in files["journal.jsonl"].splitlines()]
    assert not report["complete"] and len(rows) == 19 and rows[-1]["phase"] == "dispatch"
    assert len({d["case"] for d in rows[::2]}) == 10
    assert not idx["qualification"] and idx["do_not_replay"]

    def request_hash(q):
        return content_hash(
            dict(
                model=m["model"],
                messages=[
                    dict(role="system", content=m["system"]),
                    dict(role="user", content=q["request"]),
                ],
                stream=False,
                think=m["think"],
                keep_alive="60s",
                format=m["schema"],
                options=m["options"],
            )
        )

    for d, t, q in zip(rows[:-1:2], rows[1:-1:2], m["cases"][:9], strict=True):
        assert (
            d["phase"] == "dispatch"
            and t["phase"] == "terminal"
            and d["case"] == t["case"] == q["id"]
        )
        assert (
            d["request_sha256"] == request_hash(q)
            and t["expected"] == q["expected"]
            and d["utc"] <= t["utc"]
        )
        assert t["vram"] > 0
        actual = ""
        try:
            v = strict_object(t["raw"], maximum=4096)
            if set(v) == {"role"} and v["role"] in m["schema"]["properties"]["role"]["enum"]:
                actual = v["role"]
        except (ValueError, TypeError):
            pass
        assert actual == t["actual"] and bool(actual) == t["valid"]
        assert (actual == q["expected"] and t["finish"] == "stop") == t["passed"]
    final = rows[-1]
    q = m["cases"][9]
    assert final["case"] == q["id"] == idx["screen"]["unresolved_dispatch"] and final[
        "request_sha256"
    ] == request_hash(q)
    scored = rows[1:-1:2]
    passed = sum(x["passed"] for x in scored)
    assert passed == 7 and len(scored) == 9
    return {
        "scored": 9,
        "passed": passed,
        "unresolved_dispatch": q["id"],
        "unresolved_scored": False,
        "qualifies": False,
    }


def audit_medium_timeout(root: Path) -> dict:
    folder = root / "run449-gemma-medium-timeout"
    index = json.loads((folder / "index.json").read_bytes())
    files = {}
    for name, expected in index["files"].items():
        compressed = (folder / (name + ".gz")).read_bytes()
        raw = gzip.decompress(compressed)
        assert sha(compressed) == expected["gzip_sha256"]
        assert sha(raw) == expected["raw_sha256"] and len(raw) == expected["bytes"]
        files[name] = raw
    m = json.loads(files["manifest.json"])
    cases = json.loads((root / "audio-report-medium-v1-frozen" / "manifest.json").read_bytes())
    assert m["cases"] == cases["cases"]
    rows = [json.loads(line) for line in files["journal.jsonl"].splitlines()]
    assert len(rows) == 1 and rows[0]["phase"] == "dispatch"
    d, q = rows[0], m["cases"][0]
    assert d["case"] == q["id"] == index["unresolved_dispatch"]
    body = dict(
        model=m["model"],
        messages=[
            dict(role="system", content=m["system"]),
            dict(role="user", content=q["request"]),
        ],
        stream=False,
        think=m["think"],
        keep_alive="60s",
        format=m["schema"],
        options=m["options"],
    )
    assert d["wire_sha256"] == content_hash(body)
    assert index["scored"] == 0 and index["unresolved_scored"] is False and index["do_not_replay"]
    return {
        "scored": 0,
        "unresolved_dispatch": q["id"],
        "unresolved_scored": False,
        "qualifies": False,
    }


if __name__ == "__main__":
    root = (
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "evidence"
        / "2026-12-25-audio-medium-and-native-build"
    )
    print(
        json.dumps(
            {
                "medium": audit_medium(root),
                "timeout": audit_timeout(root),
                "medium_timeout": audit_medium_timeout(root),
            },
            indent=2,
        )
    )
