"""Reproduce the local evidence-provenance lexical and exact native screens."""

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

from potbot.evaluation.native_benchmark_liveness import audit_native_journal
from potbot.tools.temporary import TemporaryDirectory


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def regrade(root: Path) -> dict:
    index = json.loads((root / "index.json").read_bytes())
    restored = {}
    for name, entry in index.items():
        files = {}
        for filename, hashes in entry["files"].items():
            compressed = (root / name / (filename + ".gz")).read_bytes()
            raw = gzip.decompress(compressed)
            assert (
                sha(compressed) == hashes["gzip_sha256"]
                and sha(raw) == hashes["raw_sha256"]
                and len(raw) == hashes["bytes"]
            )
            files[filename] = raw
        restored[name] = files
    v1 = "run451-evidence-verification-lexical-medium-v1"
    v2 = "run452-evidence-verification-lexical-medium-v2"
    m1 = json.loads(restored[v1]["manifest.json"])
    m2 = json.loads(restored[v2]["manifest.json"])
    old_screen = {x["id"] for x in json.loads(restored[v1]["results.json"])}
    prior = {q["id"]: q for q in m1["cases"]}
    assert len(old_screen) == 12 and all(prior[k]["split"] == "screen" for k in old_screen)
    train1 = {(q["event"], q["label"]) for q in json.loads(restored[v1]["training.json"])}
    train2 = {(q["event"], q["label"]) for q in json.loads(restored[v2]["training.json"])}
    contrast = {
        (e, label) for label, seq in json.loads(restored[v2]["contrast.json"]).items() for e in seq
    }
    assert (
        train2
        == train1
        | {(prior[k]["current_event"], prior[k]["expected"]) for k in old_screen}
        | contrast
    )
    assert [q for q in m1["cases"] if q["split"] == "qualification"] == [
        q for q in m2["cases"] if q["split"] == "qualification"
    ]
    assert not old_screen & {q["id"] for q in m2["cases"]}
    out = {}
    for name in (v1, v2):
        files = restored[name]
        m = json.loads(files["manifest.json"])
        report = json.loads(files["report.json"])
        rows = json.loads(files["results.json"])
        assert all(sha(files[n]) == h for n, h in report["hashes"].items())
        train = {x["event"].casefold() for x in json.loads(files["training.json"])}
        assert len(train) == report["train_count"]
        assert len(m["cases"]) == 122 and len({q["id"] for q in m["cases"]}) == 122
        assert not train & {q["current_event"].casefold() for q in m["cases"]}
        byid = {q["id"]: q for q in m["cases"]}
        with threadpool_limits(1):
            vs = []
            for config in json.loads(files["features.json"]):
                v = TfidfVectorizer(
                    vocabulary=config["vocabulary"],
                    ngram_range=tuple(config["ngram_range"]),
                    analyzer=config["analyzer"],
                    sublinear_tf=True,
                )
                v.idf_ = np.array(config["idf"])
                vs.append(v)
            with np.load(io.BytesIO(files["weights.npz"]), allow_pickle=False) as cp:
                texts = [byid[q["id"]]["current_event"] for q in rows]
                matrix = hstack([v.transform(texts) for v in vs]).tocsr()
                predictions = cp["classes"][
                    (matrix @ cp["coefficients"].T + cp["intercept"]).argmax(axis=1)
                ]
        for row, pred in zip(rows, predictions, strict=True):
            q = byid[row["id"]]
            assert (
                row["expected"] == q["expected"]
                and row["actual"] == pred
                and row["passed"] == (pred == q["expected"])
            )
        for split in ("screen", "qualification"):
            z = [q for q in rows if q["split"] == split]
            assert (len(z), sum(q["passed"] for q in z)) == (
                report["results"][split]["scored"],
                report["results"][split]["passed"],
            )
        assert not report["results"]["qualification"]["qualified"]
        out[name] = report["results"]
    for name, files in restored.items():
        if name in (v1, v2):
            continue
        m = json.loads(files["manifest.json"])
        if name.startswith(("run453-", "run454-")):
            assert m["matched_source_sha256"] == sha(restored[v2]["manifest.json"])
            assert [
                (q["id"], q["current_event"], q["expected"], q["split"]) for q in m["cases"]
            ] == [(q["id"], q["current_event"], q["expected"], q["split"]) for q in m2["cases"]]
        else:
            assert name.startswith("run455-")
            assert len(m["cases"]) == 122
            assert len({q["id"] for q in m["cases"]}) == 122
        journal = [json.loads(x) for x in files["journal.jsonl"].splitlines()]
        assert all(
            row["vram"] / row["size"] >= 0.9 for row in journal if row["phase"] == "terminal"
        )
        # The reusable read-only auditor verifies exact native wire and enum score.
        with TemporaryDirectory(prefix="potbot-evidence-regrade-") as temp:
            directory = Path(temp)
            for n in ("manifest.json", "journal.jsonl", "report.json"):
                (directory / n).write_bytes(files[n])
            now = max(row["utc"] for row in journal) + 1
            observed = audit_native_journal(directory, now=now, deadline_s=300, worker_active=False)
        assert (
            observed["complete"] and observed["simple_enum_scores_regraded"] == observed["scored"]
        )
        assert index[name]["screen"] == {
            "scored": observed["by_split"]["screen"]["scored"],
            "passed": observed["by_split"]["screen"]["passed"],
        }
        assert (
            observed["complete"]
            and observed["scored"] == 12
            and not index[name].get("qualification")
        )
        out[name] = {"screen": index[name]["screen"], "qualified": False}
    return out


if __name__ == "__main__":
    evidence = (
        Path(__file__).resolve().parents[1]
        / "benchmarks"
        / "evidence"
        / "2026-12-25-evidence-provenance"
    )
    print(json.dumps(regrade(evidence), indent=2))
