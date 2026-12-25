"""Independently verify the archived matched native benchmark pairs (no inference)."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from potbot.domain.serialization import content_hash
from potbot.evaluation.offline_model_qualifications import _wilson
from potbot.models.native_results import strict_object


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def regrade(root: Path) -> dict:
    index = json.loads((root / "index.json").read_bytes())
    output = {}
    for name, entry in index.items():
        files = {}
        for filename, hashes in entry["files"].items():
            compressed = (root / name / (filename + ".gz")).read_bytes()
            raw = gzip.decompress(compressed)
            assert sha(compressed) == hashes["gzip_sha256"]
            assert sha(raw) == hashes["raw_sha256"] and len(raw) == hashes["bytes"]
            files[filename] = raw
        m = json.loads(files["manifest.json"])
        report = json.loads(files["report.json"])
        rows = [json.loads(line) for line in files["journal.jsonl"].splitlines()]
        assert report["complete"] and len(rows) % 2 == 0
        cases = m["cases"]
        assert len({q["id"] for q in cases}) == len(cases)
        assert len({x["case"] for x in rows[::2]}) == len(rows) // 2
        assert m["model"] == entry["model"] and m["artifact"] == entry["artifact"]
        key = next(iter(m["schema"]["properties"]))
        labels = m["schema"]["properties"][key]["enum"]
        options = m.get("options", m.get("profile"))
        counts: dict[str, list[bool]] = {}
        for d, t, q in zip(rows[::2], rows[1::2], cases[: len(rows) // 2], strict=True):
            assert d["phase"] == "dispatch" and t["phase"] == "terminal"
            assert d["case"] == t["case"] == q["id"]
            assert d["split"] == t["split"] == q["split"] and d["utc"] <= t["utc"]
            req = dict(
                model=m["model"],
                messages=[
                    dict(role="system", content=m["system"]),
                    dict(role="user", content=q.get("request", q.get("current_event"))),
                ],
                stream=False,
                think=m["think"],
                keep_alive="60s",
                format=m["schema"],
                options=options,
            )
            wire = content_hash(req)
            assert d.get("request_sha256", d.get("wire_sha256")) == wire
            assert q.get("wire_sha256", wire) == wire
            assert t["expected"] == q["expected"] and 0 < t["vram"] <= t["size"]
            actual = None
            try:
                parsed = strict_object(t["raw"], maximum=4096)
                if set(parsed) == {key} and type(parsed[key]) is str and parsed[key] in labels:
                    actual = parsed[key]
            except (ValueError, TypeError):
                pass
            passed = actual == q["expected"] and t["finish"] == "stop"
            assert passed == t["passed"]
            assert t["actual"] == actual or (actual is None and t["actual"] == "")
            counts.setdefault(q["split"], []).append(passed)
        scores = {}
        for split, results in counts.items():
            scored, passed = len(results), sum(results)
            scores[split] = dict(scored=scored, passed=passed, lower95=_wilson(passed, scored))
            expected = next(x for x in report["results"] if x["split"] == split)
            assert (scored, passed) == (expected["scored"], expected["passed"])
            assert not expected["qualified"]
            assert abs(scores[split]["lower95"] - entry["paired_regrade"][split]["lower95"]) < 1e-10
        assert entry["no_qualification"]
        output[name] = scores
    return output


if __name__ == "__main__":
    evidence = Path(__file__).resolve().parents[1] / "benchmarks" / "evidence"
    print(
        json.dumps(regrade(evidence / "2026-12-25-classification-curation-comparisons"), indent=2)
    )
