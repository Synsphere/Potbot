"""Regrade archived easy classification/recovery comparisons, without inference.

Requires numpy, scipy, scikit-learn and the Potbot source. No provider calls,
training, raw private input or live routing changes.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from threadpoolctl import threadpool_limits

from potbot.domain.serialization import content_hash
from potbot.models.native_results import strict_object


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unpack(path: Path, name: str) -> bytes:
    return gzip.decompress((path / (name + ".gz")).read_bytes())


def metrics(rows: list[dict]) -> dict:
    answer = {}
    for split in ("screen", "qualification"):
        relevant = [x for x in rows if x["split"] == split]
        answer[split] = {"scored": len(relevant), "passed": sum(x["passed"] for x in relevant)}
    return answer


def regrade(evidence: Path) -> dict:
    root = evidence / "2026-12-25-easy-recovery-classification"
    index = json.loads((root / "index.json").read_bytes())
    restored = {}
    for name, entry in index.items():
        files = {}
        for filename, hashes in entry["files"].items():
            gz = (root / name / (filename + ".gz")).read_bytes()
            raw = gzip.decompress(gz)
            assert sha(gz) == hashes["gzip_sha256"]
            assert sha(raw) == hashes["raw_sha256"] and len(raw) == hashes["bytes"]
            files[filename] = raw
        restored[name] = files

    native = "run439-nemotron-matched-easy-role-qualification"
    files = restored[native]
    manifest = json.loads(files["manifest.json"])
    report = json.loads(files["report.json"])
    source = unpack(
        evidence
        / "2026-12-25-classification-curation-comparisons"
        / "run435-qwen9b-matched-easy-role-qualification",
        "manifest.json",
    )
    assert manifest["matched_source_sha256"] == sha(source)
    assert manifest["cases"] == json.loads(source)["cases"]
    journal = [json.loads(line) for line in files["journal.jsonl"].splitlines()]
    assert report["complete"] and len(journal) % 2 == 0
    assert len({x["case"] for x in journal[::2]}) == len(journal) // 2
    for d, t, q in zip(
        journal[::2], journal[1::2], manifest["cases"][: len(journal) // 2], strict=True
    ):
        assert d["phase"] == "dispatch" and t["phase"] == "terminal"
        assert d["case"] == t["case"] == q["id"]
        assert d["split"] == t["split"] == q["split"] and d["utc"] <= t["utc"]
        body = dict(
            model=manifest["model"],
            messages=[
                dict(role="system", content=manifest["system"]),
                dict(role="user", content=q["request"]),
            ],
            stream=False,
            think=manifest["think"],
            keep_alive="60s",
            format=manifest["schema"],
            options=manifest["options"],
        )
        assert d["request_sha256"] == content_hash(body)
        assert 0.9 <= t["vram"] / t["size"] <= 1
        value = strict_object(t["raw"], maximum=4096)
        actual = value.get("role")
        valid = (
            set(value) == {"role"} and actual in manifest["schema"]["properties"]["role"]["enum"]
        )
        assert t["expected"] == q["expected"] and valid == t["valid"] and actual == t["actual"]
        assert (valid and actual == q["expected"] and t["finish"] == "stop") == t["passed"]
    result = {native: metrics(journal[1::2])}
    assert result[native] == {
        x["split"]: {"scored": x["scored"], "passed": x["passed"]} for x in report["results"]
    }

    v7 = "run441-recovery-v7-easy-independent"
    v6 = "run442-recovery-v6-easy-matched"
    v8 = "run443-recovery-v8-fresh-easy"
    prior7 = evidence / "2026-12-25-recovery-v7" / "run434"
    prior6 = (
        evidence
        / "2026-12-25-recovery-v5-and-memory-screen"
        / "run431-recovery-v6-contrast-complex"
    )
    previous_cases = json.loads(restored[v7]["manifest.json"])["cases"]
    previous_rows = json.loads(restored[v7]["results.json"])
    previous_by_id = {q["id"]: q for q in previous_cases}
    retired = {q["id"] for q in previous_rows}
    for name, prior in ((v7, prior7), (v6, prior6), (v8, None)):
        files = restored[name]
        m = json.loads(files["manifest.json"])
        rows = json.loads(files["results.json"])
        r = json.loads(files["report.json"])
        if "hashes" in r:
            assert all(sha(files[k]) == v for k, v in r["hashes"].items())
        else:
            assert sha(files["manifest.json"]) == r["manifest_sha256"]
            assert sha(files["results.json"]) == r["results_sha256"]
        checkpoints = (
            {k: unpack(prior, k) for k in ("weights.npz", "training.json", "features.json")}
            if prior is not None
            else {k: files[k] for k in ("weights.npz", "training.json", "features.json")}
        )
        for k, raw in checkpoints.items():
            assert sha(raw) == m["checkpoint"][k.split(".")[0] + "_sha256"]
        train = {(x["event"], x["label"]) for x in json.loads(checkpoints["training.json"])}
        if name == v8:
            baseline = {
                (x["event"], x["label"]) for x in json.loads(unpack(prior7, "training.json"))
            }
            newly_retired = {
                (previous_by_id[i]["current_event"], previous_by_id[i]["expected"]) for i in retired
            }
            assert train == baseline | newly_retired and len(train) == 994
            assert not train & {
                (q["current_event"], q["expected"])
                for q in previous_cases
                if q["id"] not in retired
            }
        if name == v6:
            assert m["cases"] == previous_cases
        cases = m["cases"]
        assert len(cases) == 575 and len({x["id"] for x in cases}) == 575
        assert not {x.casefold() for x, _ in train} & {x["current_event"].casefold() for x in cases}
        by_id = {q["id"]: q for q in cases}
        assert len({x["id"] for x in rows}) == len(rows)
        with threadpool_limits(1):
            vectorizers = []
            for cfg in json.loads(checkpoints["features.json"]):
                v = TfidfVectorizer(
                    vocabulary=cfg["vocabulary"],
                    ngram_range=tuple(cfg["ngram_range"]),
                    analyzer=cfg["analyzer"],
                    sublinear_tf=True,
                )
                v.idf_ = np.array(cfg["idf"])
                vectorizers.append(v)
            with np.load(io.BytesIO(checkpoints["weights.npz"]), allow_pickle=False) as cp:
                texts = [by_id[x["id"]]["current_event"] for x in rows]
                matrix = hstack([v.transform(texts) for v in vectorizers]).tocsr()
                score = matrix @ cp["coefficients"].T + cp["intercept"]
                predictions = cp["classes"][score.argmax(axis=1)]
        for x, y in zip(rows, predictions, strict=True):
            q = by_id[x["id"]]
            assert x["expected"] == q["expected"] and x["split"] == q["split"]
            assert x["actual"] == y and x["passed"] == (y == q["expected"])
        result[name] = metrics(rows)
        assert result[name] == {
            s: {k: r["results"][s][k] for k in ("scored", "passed")} for s in result[name]
        }
        assert not r["results"]["qualification"]["qualified"]
    assert all(entry["no_qualification"] for entry in index.values())
    return result


if __name__ == "__main__":
    print(
        json.dumps(
            regrade(Path(__file__).resolve().parents[1] / "benchmarks" / "evidence"), indent=2
        )
    )
