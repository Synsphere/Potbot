"""Train and evaluate a small CPU correction head using authored synthetic families."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import normalize

from potbot.controller.steering_correction import _THRESHOLD, features, score
from potbot.evaluation.offline_model_qualifications import _wilson

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks/steering-correction-v2"
OUT.mkdir(exist_ok=True)
DOMAINS = [
    ("the export", "the export is lossless", "the output was compressed"),
    ("the schedule", "the meeting is tomorrow", "it's next week"),
    ("the installation", "the model is installed", "only its metadata is available"),
    ("the render", "the render is finished", "the encoder is still running"),
    ("the permissions", "write access was granted", "only read access was granted"),
    ("the ticket", "the ticket is resolved", "the fix has not been tested"),
    ("the database", "the migration ran", "only the plan was prepared"),
    ("the report", "the totals agree", "one entry is missing"),
    ("the queue", "the queue is empty", "three jobs are waiting"),
    ("the route", "the route is available", "the server is offline"),
    ("the tests", "all tests passed", "two tests were skipped"),
    ("the backup", "the backup is recent", "the latest successful copy is old"),
]
TRAIN_POS = [
    "You were wrong to claim {a}; {b}.",
    "Your choice for {x} disregards the constraint I gave earlier.",
    "The assumption in your last answer about {x} is incorrect.",
    "You conflated two different outcomes, when {b}.",
    "Your earlier conclusion doesn't hold: {b}.",
    "You misinterpreted my instruction about {x}.",
    "I am correcting your prior decision about {x}; {b}.",
    "That's mistaken; you treated {a} as established when {b}.",
    "You overlooked a fact I already stated: {b}.",
    "Your earlier reasoning ignored the relevant evidence about {x}.",
    "You've got the semantics of {x} wrong; {b}.",
    "Your inference is unsupported; {b}.",
    "The preceding answer misrepresented the state of {x}.",
    "You should reconsider that conclusion because {b}.",
    "No, it wasn't completed; you made the wrong inference about {x}.",
]
TRAIN_NEG = [
    "Can you check your assumption about {x}?",
    "What if {a}?",
    "Since your previous answer there is an update: {b}.",
    "I'm changing the requirement for {x}, not correcting an error.",
    "Your prior conclusion about {x} was right. Continue.",
    "Could your assessment of {x} be wrong? Please investigate.",
    "What does the current evidence about {x} tell us?",
    "Please flag any incorrect assumptions about {x} in future.",
    "I forgot to mention {b}, so update the plan.",
    "The situation changed after your decision: {b}.",
    "I made an error in my request for {x}; change the specification.",
    "Review the possible defect in {x}.",
    "How did you reach the conclusion that {a}?",
    "For a test example, consider a flawed claim about {x}.",
    "Add a different feature for {x} after this job completes.",
]
SCREEN_POS = [
    "That prior conclusion of yours was incorrect: {b}.",
    "You misunderstood my original constraint on {x}.",
    "Your claim that {a} is disproved by the receipt.",
]
SCREEN_NEG = [
    "Your conclusion about {x} is correct; I have a new request.",
    "Would you check whether {a}?",
    "There has been a change since your decision: {b}.",
]
HOLD_POS = [
    "You have reached a mistaken conclusion about {x}; {b}.",
    "Your earlier claim that {a} is false. {b}.",
    "You misunderstood what I asked you to do with {x}.",
    "No, you incorrectly inferred success. {b}.",
    "That conclusion is invalid because {b}.",
    "Your last decision overlooked the constraint I provided for {x}.",
    "I am correcting your earlier answer: {b}.",
    "You've read the status of {x} incorrectly.",
    "You confused the attempted action with the result; {b}.",
    "Your assumption about {x} is contradicted by the evidence: {b}.",
    "You arrived at the wrong diagnosis of {x}; {b}.",
]
HOLD_NEG = [
    "Let's add one more task involving {x} later.",
    "I have a new preference for {x}; choose a different option from now on.",
    "What evidence supports your previous conclusion about {x}?",
    "The situation has changed since your earlier answer: {b}.",
    "Your earlier reasoning about {x} was fine; move on.",
    "Please pause the current work on {x}.",
    "For context on today's new task, {b}.",
    "The test case is about a hypothetical flawed assumption concerning {x}.",
    "It was my original instruction for {x} that was mistaken; I want to change it.",
    "Could you check whether your previous answer about {x} is still valid?",
    "Please investigate a bug in the implementation of {x}, then report back.",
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
    (ROOT / "benchmarks/steering-correction-v1/corpus.json").read_text(encoding="utf-8")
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
    (ROOT / "src/potbot/controller/steering_correction_v2.json.gz").write_bytes(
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
