"""Train and evaluate a small CPU correction head using authored synthetic families."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

from sklearn.feature_extraction import DictVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import normalize

from potbot.controller.steering_correction import (
    _V4_THRESHOLD as _THRESHOLD,
)
from potbot.controller.steering_correction import (
    features_v3 as features,
)
from potbot.controller.steering_correction import (
    score,
)
from potbot.evaluation.offline_model_qualifications import _wilson

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmarks/steering-correction-v4"
OUT.mkdir(exist_ok=True)
DOMAINS = [
    ("the channel", "the channel is connected", "the connection is not authorized"),
    ("the reservation", "the table is booked", "the restaurant has not replied"),
    ("the payment", "the payment was captured", "only authorization succeeded"),
    ("the installation", "the application is ready", "the runtime is still starting"),
    ("the output", "the output is correct", "one required field is absent"),
    ("the worker", "the job completed", "the final receipt is absent"),
    ("the test suite", "the suite is complete", "one category was omitted"),
    ("the backup", "the backup is intact", "verification failed"),
    ("the network", "the link is established", "the endpoint is unreachable"),
    ("the message", "the message was sent", "it remains a draft"),
    ("the delivery", "the delivery was received", "it is still in transit"),
    ("the package", "the package is released", "only the build exists"),
]
TRAIN_POS = [
    "Your judgement about {x} was erroneous; {b}.",
    "That conclusion is inaccurate, not just missing detail: {b}.",
    "This is a correction of your decision about {x}, rather than a changed preference.",
    "I am correcting your prior reasoning: {b}. My requirements have not changed.",
    "The facts conflict with your claim about {x}; {b}.",
    "You gave an inaccurate assessment that {a}.",
    "Your original decision was based on an erroneous premise about {x}.",
    "You were mistaken about {x}, not me.",
    "The flaw is in your judgement about {x}, not a later change of circumstances.",
    "No, {b}; you made an invalid inference.",
]
TRAIN_NEG = [
    "The judgement you made about {x} was reasonable; I now want something else.",
    "This isn't a correction of the earlier conclusion, just a new instruction for {x}.",
    "You correctly judged the state of {x}; now add a new feature.",
    "I am not correcting your reasoning about {x}, simply asking for a different result.",
    "Can you investigate whether the earlier conclusion about {x} is inaccurate?",
    "I changed the requirement for {x} after you answered.",
    "The example in the documentation is an erroneous judgement about {x}.",
    "I made the error in my description of {x}.",
    "It was my mistake, not yours, that I provided the wrong constraint about {x}.",
    "Our goal has changed, but your last conclusion about {x} was correct.",
]
SCREEN_POS = [
    "You reached an erroneous conclusion that {a}.",
    "Your previous reasoning about {x} was based on an incorrect assumption.",
    "I am correcting your interpretation of {x}: {b}.",
]
SCREEN_NEG = [
    "Your previous answer was reasonable; I now want a different approach to {x}.",
    "Can you explain the inference concerning {x}?",
    "For the next task, check {x}.",
]
HOLD_POS = [
    "You misjudged the state of {x}; {b}.",
    "That earlier conclusion of yours was wrong: {b}.",
    "The information you used does not justify the decision about {x}.",
    "You misunderstood the constraint I already gave concerning {x}.",
    "Your earlier assessment was inaccurate because {b}.",
    "I need to correct that inference you made about {x}; {b}.",
    "You've overlooked the evidence for {x}, so the previous decision is mistaken.",
    "Your claim that {a} conflicts with the actual receipt.",
    "You treated an unresolved operation as a success, even though {b}.",
    "No, you used the wrong premise about {x} to reach that answer.",
    "Your reasoning about {x} failed to account for the requirement already stated.",
]
HOLD_NEG = [
    "Could you verify whether your claim about {x} is right?",
    "I am changing the goal now; choose a different solution for {x}.",
    "The earlier conclusion about {x} was sound, but I have more context.",
    "One more task for later: check {x}.",
    "A new event has arrived since your answer: {b}.",
    "Please stop working on {x} immediately.",
    "I gave you the wrong specification for {x}; here's the new one.",
    "Can you give an example of incorrect reasoning about {x}?",
    "The implementation of {x} has a bug; please debug it.",
    "Your original interpretation of {x} was correct. Continue with the next item.",
    "What would happen if {a}?",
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
    (ROOT / "benchmarks/steering-correction-v3/corpus.json").read_text(encoding="utf-8")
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
    (ROOT / "src/potbot/controller/steering_correction_v4.json.gz").write_bytes(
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
