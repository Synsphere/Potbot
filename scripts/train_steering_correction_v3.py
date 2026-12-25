"""Train and evaluate a small CPU correction head using authored synthetic families."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import normalize

from potbot.controller.steering_correction import _THRESHOLD, score
from potbot.controller.steering_correction import features_v3 as features
from potbot.evaluation.offline_model_qualifications import _wilson

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks/steering-correction-v3"
OUT.mkdir(exist_ok=True)
DOMAINS = [
    ("the playback", "the track played", "the player never started"),
    ("the import", "the archive was imported", "only its checksum was checked"),
    ("the sync", "the folders match", "the latest file is missing"),
    ("the render", "the image is final", "the preview is unfinished"),
    ("the refund", "the payment was returned", "the refund is pending"),
    ("the account", "the account is connected", "login is still required"),
    ("the deployment", "the service was deployed", "only the tests ran"),
    ("the playlist", "the song was accepted", "the pitch is awaiting review"),
    ("the connection", "the handshake succeeded", "the server timed out"),
    ("the file transfer", "the file was delivered", "the transfer was rejected"),
    ("the worker", "the worker is idle", "the worker is still executing"),
    ("the patch", "the patch is merged", "it has only been prepared"),
]
TRAIN_POS = [
    "Your inference about {x} is invalid because {b}.",
    "You gave a mistaken conclusion about {x}.",
    "That answer of yours incorrectly treats {a} as verified.",
    "Your decision on {x} ignored the requirement I gave previously.",
    "You misrepresented the facts: {b}.",
    "You've had a false premise about {x}.",
    "This is a correction to your earlier assessment: {b}.",
    "You missed my prior instruction about {x}.",
    "You assumed that {a}, although the receipt shows {b}.",
    "Your explanation of {x} was wrong, not just incomplete.",
]
TRAIN_NEG = [
    "Your earlier reasoning about {x} was accurate, continue.",
    "Your original conclusion on {x} was sound; I'm changing the scope.",
    "The previous answer about {x} was fine; please do the next task.",
    "I agree with the decision you made about {x}.",
    "Would you investigate if your conclusion about {x} is still valid?",
    "Please add a report on {x}.",
    "This is my mistake in the specification for {x}; new requirement from now on.",
    "New information after your last answer: {b}.",
    "The example contains a false assertion about {x}.",
    "I want to check the reasoning behind {x} before choosing.",
]
SCREEN_POS = [
    "The evidence rules out your assessment that {a}.",
    "Your choice was based on a mistaken premise; {b}.",
    "You overlooked my explicit constraint for {x}.",
]
SCREEN_NEG = [
    "Your assessment about {x} was reasonable, let's continue.",
    "Would you verify whether {a}?",
    "A new constraint has arrived for {x}.",
]
HOLD_POS = [
    "Your earlier judgement about {x} was erroneous: {b}.",
    "You have the wrong interpretation of {x}; {b}.",
    "No, that's an inaccurate conclusion about {x}.",
    "You missed a prior requirement when deciding how to handle {x}.",
    "Your earlier claim is inconsistent with the evidence: {b}.",
    "You've inferred the result incorrectly; {b}.",
    "Your diagnosis of {x} was mistaken, because {b}.",
    "I am correcting your reasoning about {x}, not changing my request.",
    "The premise behind your decision is false: {b}.",
    "You misinterpreted the evidence for {x} and made an incorrect choice.",
    "That is a flawed inference from the receipt; {b}.",
]
HOLD_NEG = [
    "I agree with your inference about {x}; proceed to the next step.",
    "There is an updated requirement for {x} since your last answer.",
    "Could you explain whether your premise about {x} is correct?",
    "The example addresses an erroneous claim about {x}, not your current work.",
    "I gave the wrong instruction about {x}; let me change it.",
    "Your decision about {x} was valid, but I have another idea.",
    "What if the receipt indicates that {a}?",
    "Stop working on {x} for now.",
    "Please diagnose the defect in the implementation of {x}.",
    "Just so you know, {b}, which is new information.",
    "Your reasoning on {x} was fine; take on a new task now.",
]


def rows(pos, neg, indices, split):
    return [
        {
            "split": split,
            "family": f"{split}-{label}-{i}",
            "text": template.format(x=DOMAINS[j][0], a=DOMAINS[j][1], b=DOMAINS[j][2]),
            "label": label,
        }
        for label, templates in [(1, pos), (0, neg)]
        for i, template in enumerate(templates)
        for j in indices
    ]


retired = json.loads(
    (ROOT / "benchmarks/steering-correction-v2/corpus.json").read_text(encoding="utf-8")
)
train = [
    {**row, "split": "train", "family": "retired-v1-" + row["family"]} for row in retired
] + rows(TRAIN_POS, TRAIN_NEG, range(6), "train")
screen = rows(SCREEN_POS, SCREEN_NEG, (8, 9), "screen")
holdout = rows(HOLD_POS, HOLD_NEG, (7, 8, 9, 10, 11), "qualification")
assert len(screen) == 12 and len(holdout) == 110
assert len({r["text"] for r in train + screen + holdout}) == len(train + screen + holdout)
vec = DictVectorizer()
X = normalize(vec.fit_transform([features(r["text"]) for r in train]))
clf = LogisticRegression(C=6, class_weight="balanced", max_iter=2000, random_state=839)
clf.fit(X, [r["label"] for r in train])
artifact = {
    "schema": "potbot-steering-correction-v1",
    "feature_profile": "discourse-v3",
    "threshold": _THRESHOLD,
    "intercept": float(clf.intercept_[0]),
    "weights": {
        k: float(v) for k, v in zip(vec.get_feature_names_out(), clf.coef_[0], strict=True)
    },
    "qualified": False,
}
results = []
for row in screen + holdout:
    prediction = score(row["text"], artifact)
    results.append(
        {
            **row,
            "score": prediction,
            "predicted": int(prediction >= _THRESHOLD),
            "passed": int(prediction >= _THRESHOLD) == row["label"],
        }
    )
    # Match the runtime no-dependency evaluator against sklearn's numeric output.
    expected = clf.predict_proba(normalize(vec.transform([features(row["text"])])))[0, 1]
    assert abs(prediction - expected) < 1e-9
report = {}
for split in ("screen", "qualification"):
    group = [r for r in results if r["split"] == split]
    passed = sum(r["passed"] for r in group)
    report[split] = {
        "scored": len(group),
        "passed": passed,
        "wilson_lower_95": _wilson(passed, len(group)),
        "false_positive": sum(r["label"] == 0 and r["predicted"] == 1 for r in group),
        "false_negative": sum(r["label"] == 1 and r["predicted"] == 0 for r in group),
    }
artifact["qualified"] = (
    report["screen"]["passed"] >= 11
    and report["qualification"]["passed"] >= 109
    and report["qualification"]["false_positive"] == 0
)
raw = json.dumps(artifact, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
for name, value in [
    ("corpus.json", train + screen + holdout),
    ("results.json", results),
    (
        "report.json",
        {
            **report,
            "qualified": artifact["qualified"],
            "train_count": len(train),
            "retired_v1_count": len(retired),
            "checkpoint_sha256": hashlib.sha256(raw).hexdigest(),
            "threshold": _THRESHOLD,
        },
    ),
]:
    (OUT / name).write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
(OUT / "checkpoint.json.gz").write_bytes(gzip.compress(raw, mtime=0))
if artifact["qualified"]:
    (ROOT / "src/potbot/controller/steering_correction_v3.json.gz").write_bytes(
        gzip.compress(raw, mtime=0)
    )
print(
    json.dumps(
        {
            **report,
            "qualified": artifact["qualified"],
            "checkpoint_sha256": hashlib.sha256(raw).hexdigest(),
        },
        indent=2,
    )
)
