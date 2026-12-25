"""Independently reproduce frozen lexical recovery v7 from retained artifacts.

Requires numpy/scipy/scikit-learn, no network, no provider or tool dispatch.
The qualification only covers the bounded typed cause classification contract.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import numpy as np
from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def raw(path: Path, name: str) -> bytes:
    compressed = path / (name + ".gz")
    return (
        gzip.decompress(compressed.read_bytes())
        if compressed.exists()
        else (path / name).read_bytes()
    )


def regrade(path: Path) -> dict[str, Any]:
    report = json.loads(raw(path, "report.json"))
    for filename, expected in report["hashes"].items():
        if digest(raw(path, filename)) != expected:
            raise ValueError("Retained artifact digest mismatch")
    train = json.loads(raw(path, "training.json"))
    manifest = json.loads(raw(path, "manifest.json"))
    cases = manifest["cases"]
    expected = json.loads(raw(path, "results.json"))
    events = {row["event"] for row in train}
    test = {row["current_event"] for row in cases}
    if len(test) != 122 or not events.isdisjoint(test) or len(train) != 660:
        raise ValueError("Training/holdout identities are not disjoint and fixed")
    if len({row["id"] for row in cases}) != 122:
        raise ValueError("Duplicate holdout identity")
    vectorizers = []
    for config in json.loads(raw(path, "features.json")):
        vectorizer = TfidfVectorizer(
            vocabulary=config["vocabulary"],
            ngram_range=tuple(config["ngram_range"]),
            analyzer=config["analyzer"],
            sublinear_tf=True,
        )
        vectorizer.idf_ = np.array(config["idf"])
        vectorizers.append(vectorizer)
    checkpoint = np.load(io.BytesIO(raw(path, "weights.npz")), allow_pickle=False)
    matrix = hstack(
        [v.transform([case["current_event"] for case in cases]) for v in vectorizers]
    ).tocsr()
    scores = matrix @ checkpoint["coefficients"].T + checkpoint["intercept"]
    predictions = checkpoint["classes"][scores.argmax(axis=1)]
    actual = [
        {
            "id": case["id"],
            "split": case["split"],
            "expected": case["expected"],
            "actual": str(prediction),
            "passed": case["expected"] == prediction,
        }
        for case, prediction in zip(cases, predictions, strict=True)
    ]
    if actual != expected:
        raise ValueError("Frozen checkpoint cannot reproduce retained predictions")
    stats = {}
    for split, horizon, minimum in (("screen", 12, 11), ("qualification", 110, 109)):
        rows = [row for row in actual if row["split"] == split]
        passed = sum(row["passed"] for row in rows)
        if len(rows) != horizon or passed < minimum:
            raise ValueError("Retained qualification does not meet fixed horizon")
        stats[split] = {"scored": len(rows), "passed": passed}
    return {
        "scope": manifest["scope"],
        "train_unique": len(train),
        "independent_events": len(test),
        "all_predictions_reproduced": True,
        "weights_sha256": report["hashes"]["weights.npz"],
        "features_sha256": report["hashes"]["features.json"],
        "manifest_sha256": report["hashes"]["manifest.json"],
        "results_sha256": report["hashes"]["results.json"],
        "results": stats,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    print(json.dumps(regrade(args.path), indent=2))
