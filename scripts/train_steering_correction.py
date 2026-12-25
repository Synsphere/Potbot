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
OUT = ROOT / "benchmarks/steering-correction-v1"
OUT.mkdir(exist_ok=True)
DOMAINS = [
    ("the download", "the download finished", "only the request was accepted"),
    ("the cache", "the cache is empty", "cached records remain"),
    ("the release", "the release is public", "it is only a draft"),
    ("the build", "the build passed", "the compile step failed"),
    ("the file", "the file was deleted", "the file still exists"),
    ("the deadline", "the deadline is Friday", "it is Thursday"),
    ("the benchmark", "the model qualified", "the full holdout is pending"),
    ("the connection", "the service is online", "the handshake timed out"),
    ("the invoice", "the invoice was paid", "it remains outstanding"),
    ("the booking", "the booking is confirmed", "it was only requested"),
    ("the test", "the test covers every path", "the error branch was skipped"),
    ("the display", "the window closed", "it was hidden"),
]
# Separate templates by semantic phrasing families. Content is entirely synthetic.
TRAIN_POS = [
    "Your conclusion about {x} is wrong; {b}.",
    "You incorrectly assumed {a}. In fact {b}.",
    "That inference was mistaken: {b}.",
    "You misread the evidence about {x}; {b}.",
    "Your reasoning skipped the fact that {b}.",
    "No, you have misunderstood my point about {x}. {b}.",
    "That isn't what I said. You inferred {a}, but {b}.",
    "The decision you made about {x} is based on a false premise: {b}.",
    "You confused an attempt with completion. {b}.",
    "You got {x} backwards; {b}.",
    "Correct your previous claim that {a}: {b}.",
    "That answer is inaccurate because {b}.",
    "Your assessment of {x} is not supported by the evidence. {b}.",
    "The problem is your assumption, not the tool. {b}.",
    "That's a flawed reasoning step, since {b}.",
    "You interpreted {x} as success, even though {b}.",
    "You selected that option for the wrong reason. {b}.",
    "You've overlooked the distinction: {b}.",
    "You mixed up the two states of {x}; {b}.",
    "Your earlier statement that {a} was incorrect.",
    "You should not infer {a} from that observation; {b}.",
    "That is a correction to your earlier reasoning about {x}: {b}.",
    "You are treating an unverified claim as established. {b}.",
    "You overlooked my original requirement for {x}; that's why the choice was wrong.",
]
TRAIN_NEG = [
    "I have changed my mind about {x}; let's use a different approach.",
    "Next, add a report for {x}.",
    "For context, {b}.",
    "Stop the current task on {x} now.",
    "Could you explain the reasoning behind {x}?",
    "That conclusion about {x} was correct. Continue.",
    "If {a}, then please proceed.",
    "The source code has a bug; investigate {x}.",
    "I prefer a different option for {x} now.",
    "New information just arrived: {b}.",
    "Once you finish, check {x}.",
    "I am not correcting your earlier reasoning; I am changing the requirement for {x}.",
    "Please review whether {a}.",
    "Could this be wrong? Please check {x}.",
    "Your assessment of {x} looks right; add more detail.",
    "Can you compare two approaches to {x}?",
    "We need to avoid a flawed conclusion about {x} in the future.",
    "The example describes a false premise about {x}.",
    "Fix the spelling of {x}, then continue.",
    "The original decision about {x} was fine, but the scope has changed.",
    "I forgot to mention that {b}.",
    "Please test {x} for failures.",
    "This is a new task, not a correction: review {x}.",
    "Maybe we should try a different design for {x}.",
]
SCREEN_POS = [
    "You drew the wrong conclusion about {x}; {b}.",
    "Your earlier inference contradicts the facts: {b}.",
    "That's not the result you claimed: {b}.",
]
SCREEN_NEG = [
    "After this, investigate {x}.",
    "My preference has changed; try another option for {x}.",
    "Is your explanation of {x} based on the current evidence?",
]
HOLD_POS = [
    "You've made an incorrect inference: {b}, rather than {a}.",
    "No, your claim about {x} doesn't follow from the receipt; {b}.",
    "You are mistaken about {x}. The actual fact is {b}.",
    "That prior decision rests on the wrong assumption that {a}.",
    "You missed the evidence that {b} when reaching your conclusion.",
    "I need to correct your assessment: {b}.",
    "Your interpretation of {x} is flawed, since {b}.",
    "You're conflating the two outcomes again; {b}.",
    "The evidence disproves your earlier claim that {a}.",
    "You answered the wrong question about {x}; that was not my request.",
    "Your decision ignored a constraint I had already specified for {x}.",
]
HOLD_NEG = [
    "I now want a different result for {x}, irrespective of your previous reasoning.",
    "I'm asking for an additional check on {x} when you have time.",
    "Just an update since your last answer: {b}.",
    "The previous reasoning was sound; adapt to the new requirement for {x}.",
    "Can you verify whether your assumption about {x} is correct?",
    "Pause work on {x} until I reply.",
    "What would you do if {a}?",
    "The example illustrates a mistaken inference about {x}.",
    "There is an unrelated flaw in the implementation of {x}; diagnose it.",
    "I meant to ask a different question about {x}; that was my mistake.",
    "No changes to your reasoning are needed; provide a summary of {x}.",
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


train = rows(TRAIN_POS, TRAIN_NEG, range(8), "train")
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
    (ROOT / "src/potbot/controller/steering_correction_v1.json.gz").write_bytes(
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
