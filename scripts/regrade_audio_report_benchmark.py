"""Offline audit and regrade of synthetic audio report interpretation comparisons."""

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


def eq(a, b):
    return None if a is None or b is None else a == b


def cond(value, fn):
    return None if value is None else fn(value)


def decide(family: str, r: dict, v2: bool) -> str:
    """Independent evaluator for the explicitly stated report acceptance policies."""
    if family == "format":
        if v2:
            values = [eq(r["observed"][k], r["required"][k]) for k in r["required"]]
        else:
            allowed = {
                "container": {"WAV"},
                "channels": {2},
                "sample_rate_hz": {44100, 48000},
                "bit_depth": {16, 24},
                "encoding": {"PCM"},
            }
            values = [None if r[k] is None else r[k] in a for k, a in allowed.items()]
    elif family == "duration":
        values = [
            None
            if None in (r["frames"], r["sample_rate_hz"], r["duration_seconds"])
            else r["frames"] == r["sample_rate_hz"] * r["duration_seconds"]
        ]
    elif family == "peak":
        limit = r["maximum_true_peak_dbTP"] if v2 else -1
        values = [
            cond(r["true_peak_dbTP"], lambda x: x <= limit),
            cond(r["clipped_samples"], lambda x: x == 0),
        ]
    elif family == "beats":
        match = (
            eq(r["observed_fingerprint"], r["requested_fingerprint"])
            if v2
            else r["source_identity_matches"]
        )
        values = [
            match,
            None
            if r["artist_phase_review"] in (None, "pending")
            else r["artist_phase_review"] == "approved",
            cond(r["beat_count" if v2 else "observed_beats"], lambda x: x > 0),
            cond(r["downbeat_count" if v2 else "observed_downbeats"], lambda x: x > 0),
        ]
    elif family == "stems":
        values = [
            eq(r[k], r[ref])
            for k, ref in (
                ("stem_a_frames", "reference_frames"),
                ("stem_b_frames", "reference_frames"),
                ("stem_a_rate", "reference_rate"),
                ("stem_b_rate", "reference_rate"),
            )
        ]
    elif family == "loop":
        duration = r["duration_ms" if v2 else "source_duration_ms"]
        values = [
            r["start_verified_beat"],
            r["end_verified_beat"],
            cond(r["start_ms"], lambda x: x >= 0),
            None if None in (r["start_ms"], r["end_ms"]) else r["start_ms"] < r["end_ms"],
            None if None in (r["end_ms"], duration) else r["end_ms"] <= duration,
        ]
    elif family == "source":
        values = [
            eq(r["observed_fingerprint"], r["requested_fingerprint"])
            if v2
            else r["exact_source_hash_matches"],
            r["sample_clock_verified"],
            cond(r["basis" if v2 else "findings_basis"], lambda x: x == "measured"),
        ]
    elif family == "stem_mix":
        limit = r["allowed_residual_dbFS"] if v2 else -40
        values = [
            cond(r["residual_rms_dbFS"], lambda x: x <= limit),
            eq(r["reference_frames"], r["reconstructed_frames"]),
        ]
    else:
        raise ValueError(family)
    if any(x is False for x in values):
        return "reject"
    if any(x is None for x in values):
        return "need_evidence"
    return "accept"


def semantic_audit(manifest: dict, v2: bool) -> dict:
    sets: dict[str, set[str]] = collections.defaultdict(set)
    for q in manifest["cases"]:
        assert sha(q["request"].encode()) == q["lineage_sha256"]
        payload = json.loads(q["request"])
        assert decide(q["family"], payload["report"], v2) == q["expected"]
        payload["report"].pop("analysis_id", None)
        sets[q["split"]].add(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    return dict(
        total_semantic_unique=len(sets["screen"] | sets["qualification"]),
        screen_unique=len(sets["screen"]),
        holdout_unique=len(sets["qualification"]),
        screen_holdout_overlap=len(sets["screen"] & sets["qualification"]),
    )


def regrade(root: Path) -> dict:
    index = json.loads((root / "index.json").read_bytes())
    all_files = {}
    for name, entry in index.items():
        files = {}
        for f, hashes in entry["files"].items():
            gz = (root / name / (f + ".gz")).read_bytes()
            raw = gzip.decompress(gz)
            assert (
                sha(gz) == hashes["gzip_sha256"]
                and sha(raw) == hashes["raw_sha256"]
                and len(raw) == hashes["bytes"]
            )
            files[f] = raw
        all_files[name] = files
    v1 = "run444-qwen08b-cpu-audio-report-easy"
    v2 = "audio-report-easy-v2-frozen"
    result = {}
    for name, files in all_files.items():
        m = json.loads(files["manifest.json"])
        fresh = name == v2 or "v2" in name
        audit = semantic_audit(m, fresh)
        assert audit == index[name]["semantic_audit"]
        if name == v2:
            assert audit == {
                "total_semantic_unique": 575,
                "screen_unique": 12,
                "holdout_unique": 563,
                "screen_holdout_overlap": 0,
            }
            result[name] = {"semantic_audit": audit, "holdout_unscored": True}
            continue
        if name != v1:
            source = all_files[v2 if fresh else v1]["manifest.json"]
            assert m.get("frozen_cohort_sha256", m.get("matched_source_sha256")) == sha(source)
            assert m["cases"] == json.loads(source)["cases"]
        report = json.loads(files["report.json"])
        rows = [json.loads(x) for x in files["journal.jsonl"].splitlines()]
        assert report["complete"] and len(rows) == 24 and len({d["case"] for d in rows[::2]}) == 12
        for d, t, q in zip(rows[::2], rows[1::2], m["cases"][:12], strict=True):
            assert (
                d["phase"] == "dispatch"
                and t["phase"] == "terminal"
                and d["case"] == t["case"] == q["id"]
            )
            assert (
                d["split"] == t["split"] == q["split"] and d["utc"] <= t["utc"] and t["vram"] == 0
            )
            req = dict(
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
            assert content_hash(req) == d["wire_sha256"] and t["expected"] == q["expected"]
            value = strict_object(t["raw"], maximum=4096)
            actual = value["decision"]
            assert (
                set(value) == {"decision"}
                and actual in m["schema"]["properties"]["decision"]["enum"]
            )
            assert (
                actual == t["actual"]
                and (actual == q["expected"] and t["finish"] == "stop") == t["passed"]
            )
        passed = sum(x["passed"] for x in rows[1::2])
        assert (report["results"][0]["scored"], report["results"][0]["passed"]) == (12, passed)
        assert report["results"][1]["scored"] == 0 and index[name]["no_qualification"]
        assert index[name]["screen"] == {"scored": 12, "passed": passed}
        result[name] = {"screen": f"{passed}/12", "semantic_audit": audit, "qualified": False}
    return result


if __name__ == "__main__":
    evidence = (
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "evidence"
        / "2026-12-25-audio-report-benchmark"
    )
    print(json.dumps(regrade(evidence), indent=2))
