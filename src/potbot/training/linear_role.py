"""Deterministic CPU training for the existing numeric role-classifier family."""

from __future__ import annotations

import json
import re
from importlib import import_module
from pathlib import Path

from potbot.domain.model_specialization import MODEL_ROLES

from .lifecycle import _prompt_identity, _read_rows, digest


def corpus(path: Path) -> list[tuple[str, str]]:
    """Read the pinned original labelled corpus, not unverified model answers."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        label, separator, text = line.partition("|")
        if not separator or label not in MODEL_ROLES or not text.strip():
            raise ValueError("Expected original role corpus with role|prompt records")
        rows.append((text, label))
    if not rows:
        raise ValueError("Empty original role corpus")
    return rows


def _tail(text: str) -> str:
    parts = re.split(r"(?<=[.!?;])\s+", text)
    return " ".join(parts[1:]) if len(parts) > 1 else text


def fit(base: Path, output: Path, train: Path, validation: Path | None) -> None:
    np = import_module("numpy")
    sp = import_module("scipy.sparse")
    sklearn = import_module("sklearn")
    TfidfVectorizer = import_module("sklearn.feature_extraction.text").TfidfVectorizer
    LogisticRegression = import_module("sklearn.linear_model").LogisticRegression

    original = corpus(base)
    examples, train_hash = _read_rows(train)
    held_out, validation_hash = _read_rows(validation) if validation is not None else ((), None)
    original_prompts = {_prompt_identity(text) for text, _ in original}
    if any(_prompt_identity(text) in original_prompts for text, _ in examples):
        raise ValueError("Retained role examples overlap original corpus")
    labels: dict[str, str] = {}
    rows = []
    for text, label in [*original, *examples]:
        prompt = _prompt_identity(text)
        if label not in MODEL_ROLES or (prompt in labels and labels[prompt] != label):
            raise ValueError("Invalid or conflicting role label")
        if prompt not in labels:
            rows.append((text, label))
        labels[prompt] = label
    if any(
        _prompt_identity(text) in labels or label not in MODEL_ROLES for text, label in held_out
    ):
        raise ValueError("Role validation overlaps original or new training prompts")
    if set(labels.values()) != set(MODEL_ROLES):
        raise ValueError("Original plus retained corpus must cover all roles")
    output.mkdir()
    (output / "INCOMPLETE").touch()
    texts = [text for text, _ in rows]
    vectorizers = [
        TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, strip_accents="unicode"),
        TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True),
        TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, strip_accents="unicode"),
        TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True),
    ]

    def inputs(strings: list[str]) -> list[list[str]]:
        return [strings, strings, [_tail(s) for s in strings], [_tail(s) for s in strings]]

    matrix = sp.hstack(
        [v.fit_transform(t) for v, t in zip(vectorizers, inputs(texts), strict=True)]
    ).tocsr()
    model = LogisticRegression(C=10, class_weight="balanced", max_iter=2000, random_state=839)
    model.fit(matrix, [label for _, label in rows])
    config = {
        "word_ngrams": [1, 2],
        "char_ngrams": [3, 5],
        "tail_weight": 1,
        "regularization_C": 10,
        "class_weight": "balanced",
        "seed": 839,
        "max_iter": 2000,
    }
    artifact = {
        "config": config,
        "labels": model.classes_.tolist(),
        "coefficients": model.coef_.tolist(),
        "intercept": model.intercept_.tolist(),
        "vectorizers": [
            {
                "vocabulary": v.vocabulary_,
                "idf": v.idf_.tolist(),
                "analyzer": v.analyzer,
                "ngram_range": v.ngram_range,
            }
            for v in vectorizers
        ],
    }
    checkpoint = output / "checkpoint.json"
    checkpoint.write_text(
        json.dumps(artifact, sort_keys=True, separators=(",", ":"), allow_nan=False),
        encoding="utf-8",
    )
    passed = 0
    if held_out:
        matrix = sp.hstack(
            [
                v.transform(t)
                for v, t in zip(vectorizers, inputs([text for text, _ in held_out]), strict=True)
            ]
        ).tocsr()
        passed = sum(a == b for a, (_, b) in zip(model.predict(matrix), held_out, strict=True))
    manifest = {
        "schema": "potbot-linear-role-training-v1",
        "base_sha256": digest(base),
        "training_sha256": train_hash,
        "validation_sha256": validation_hash,
        "training_count": len(rows),
        "validation_count": len(held_out),
        "validation_passed": int(passed),
        "checkpoint_sha256": digest(checkpoint),
        "versions": {"sklearn": sklearn.__version__, "numpy": np.__version__},
        "qualified": False,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    (output / "INCOMPLETE").unlink()


def verify_candidate(output: Path) -> None:
    if (output / "INCOMPLETE").exists():
        raise ValueError("Incomplete linear-role candidate")
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if (
        manifest.get("schema") != "potbot-linear-role-training-v1"
        or manifest.get("qualified") is not False
    ):
        raise ValueError("Invalid linear-role manifest")
    if digest(output / "checkpoint.json") != manifest.get("checkpoint_sha256"):
        raise ValueError("Linear-role checkpoint SHA-256 mismatch")
    artifact = json.loads((output / "checkpoint.json").read_text(encoding="utf-8"))
    if set(artifact.get("labels", [])) != set(MODEL_ROLES):
        raise ValueError("Linear-role checkpoint taxonomy mismatch")
