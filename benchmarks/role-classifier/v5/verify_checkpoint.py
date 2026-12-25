#!/usr/bin/env python3
"""Reproduce the exact offline role-classifier checkpoint and qualification.
Requires the recorded NumPy, SciPy and scikit-learn versions. No model downloads,
network calls, executable serialization or live routing.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np
import scipy.sparse as sp
import sklearn
from sklearn.feature_extraction.text import TfidfVectorizer


def tail(text: str) -> str:
    parts = re.split(r"(?<=[.!?;])\s+", text)
    return " ".join(parts[1:]) if len(parts) > 1 else text


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class RoleClassifier:
    def __init__(self, directory: Path):
        self.directory = directory
        self.evidence = json.loads((directory / "evidence.json").read_bytes())
        raw = gzip.decompress((directory / "checkpoint.json.gz").read_bytes())
        if digest(raw) != self.evidence["checkpoint_sha256"]:
            raise ValueError("Checkpoint digest mismatch")
        self.spec = json.loads(raw)
        self.labels = self.spec["labels"]
        self.vecs = []
        for i, x in enumerate(self.spec["vectorizers"]):
            v = TfidfVectorizer(
                vocabulary=x["vocabulary"],
                analyzer=x["analyzer"],
                ngram_range=tuple(x["ngram_range"]),
                sublinear_tf=True,
                strip_accents="unicode" if i == 0 else None,
            )
            v.idf_ = np.asarray(x["idf"])
            self.vecs.append(v)
        self.coef = np.asarray(self.spec["coefficients"])
        self.intercept = np.asarray(self.spec["intercept"])

    def logits(self, texts: list[str]) -> Any:
        if not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("Nonempty text required")
        tail_texts = [tail(t) for t in texts]
        matrix = sp.hstack(
            [
                v.transform(t)
                for v, t in zip(self.vecs, [texts, texts, tail_texts, tail_texts], strict=True)
            ]
        ).tocsr()
        logits = matrix @ self.coef.T + self.intercept
        if not np.isfinite(logits).all():
            raise ValueError("Nonfinite model output")
        return logits

    def classify(self, text: str) -> str:
        return self.labels[int(np.argmax(self.logits([text])[0]))]


def verify(directory: Path) -> dict[str, Any]:
    model = RoleClassifier(directory)
    evidence = model.evidence
    for name, sha in evidence["source_files"].items():
        if digest((directory / name).read_bytes()) != sha:
            raise ValueError(f"Evidence digest mismatch: {name}")
    training = json.loads((directory / "training-manifest.json").read_bytes())
    if (
        sklearn.__version__ != training["versions"]["sklearn"]
        or np.__version__ != training["versions"]["numpy"]
    ):
        raise ValueError("Use the recorded sklearn and NumPy versions")
    holdout = json.loads((directory / "holdout-manifest.json").read_bytes())
    records = [
        json.loads(line) for line in (directory / "holdout-journal.jsonl").read_text().splitlines()
    ]
    scored = {r["case"]: r for r in records if r["model"] == "augmented-v5"}
    cases = holdout["cases"]
    train = [
        line.split("|", 1)[1]
        for line in (directory / "train-combined.txt").read_text().splitlines()
    ]
    dev = [
        line.split("|", 1)[1] for line in (directory / "complex-dev.txt").read_text().splitlines()
    ]
    assert len(train) == len(set(train)) == 639
    assert len(cases) == len(scored) == 122 and not {c["text"] for c in cases} & set(train + dev)
    logits = model.logits([c["text"] for c in cases])
    counts = {"screen": 0, "qualification": 0}
    totals = {"screen": 0, "qualification": 0}
    for c, row in zip(cases, logits, strict=True):
        r = scored[c["id"]]
        pred = model.labels[int(np.argmax(row))]
        assert pred == r["predicted"] and c["expected"] == r["expected"]
        assert r["input_sha256"] == digest(c["text"].encode())
        assert r["model_sha256"] == evidence["checkpoint_sha256"]
        assert np.allclose(row, np.asarray(r["logits"]), rtol=1e-8, atol=1e-8)
        assert r["passed"] == (pred == c["expected"])
        counts[c["split"]] += int(r["passed"])
        totals[c["split"]] += 1
    assert counts == {"screen": 12, "qualification": 109} and totals == {
        "screen": 12,
        "qualification": 110,
    }
    return {
        "model": evidence["model"],
        "checkpoint_sha256": evidence["checkpoint_sha256"],
        "screen": counts["screen"],
        "qualification": counts["qualification"],
        "scored": totals,
        "scope": evidence["scope"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--classify")
    args = parser.parse_args()
    if args.classify is None:
        print(json.dumps(verify(args.directory), indent=2))
    else:
        print(
            json.dumps({"specialization": RoleClassifier(args.directory).classify(args.classify)})
        )
