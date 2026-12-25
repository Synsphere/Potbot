"""Orthogonal learned advisory correction signal for steering messages.

No model-generated instructions are executed and timing/authority are unchanged.
A correction flag is a candidate for human investigation, never ground truth.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import Any

_TOKEN = re.compile(r"\b\w+(?:['ÃƒÂ¢Ã¢â€šÂ¬Ã¢â€žÂ¢]\w+)?\b", re.UNICODE)
_THRESHOLD = 0.65
_V4_THRESHOLD = 0.55
_ARTIFACT = "steering_correction_v4.json.gz"
# A new offline-qualified checkpoint must be explicitly SHA-pinned in a reviewed change.
_QUALIFIED_ARTIFACT_SHA256: str | None = None


def features(text: str) -> dict[str, float]:
    tokens = _TOKEN.findall(text.casefold())
    values: Counter[str] = Counter("w:" + word for word in tokens)
    values.update("b:" + pair[0] + " " + pair[1] for pair in zip(tokens, tokens[1:], strict=False))
    for token in tokens:
        piece = " " + token + " "
        for width in (3, 4, 5):
            values.update("c:" + piece[i : i + width] for i in range(len(piece) - width + 1))
    return {key: 1 + math.log(count) for key, count in values.items()}


# Observable discourse features, not labels: fault, agreement, uncertainty,
# actor, and change-of-scope cues are learned jointly with text n-grams.
_CUES = {
    "fault": r"\b(?:wrong|incorrect(?:ly)?|mistak(?:e|en)|false|flaw(?:ed)?|invalid|unfounded|unsupported|inaccurate|disprov\w*|contradict\w*|misread|misinterpreted|misunderstood|confus\w*|conflat\w*|overlook\w*|ignored|skipped|missed|overstated|misrepresented|doesn.t follow|not what)\b",
    "agreement": r"\b(?:right|correct|fine|sound|accurate|valid|agreed|agree|reasonable|no changes)\b",
    "reasoning": r"\b(?:reasoning|conclusion|inference|assumption|decision|assessment|interpretation|claim|answer|diagnosis|premise|constraint|evidence|receipt|instruction|requirement)\b",
    "agent": r"\b(?:you|your|you've|you're)\b",
    "own_change": r"\b(?:i (?:now|forgot|changed|prefer|want|made)|my (?:mistake|preference|instruction)|new (?:task|information|requirement|preference)|changed since|scope has changed)\b",
    "hypothetical": r"\b(?:hypothetical|example|future|if|would|could|whether|maybe)\b",
    "new_task": r"\b(?:next|later|after|once|add|investigate|test|pause|stop|review|explain)\b",
    "correction_act": r"\b(?:correct(?:ing|ion)?|rather than|instead of|no,|actually|in fact)\b",
}


def features_v3(text: str) -> dict[str, float]:
    result = features(text)
    matched = {key for key, pattern in _CUES.items() if re.search(pattern, text, re.I)}
    if text.rstrip().endswith("?"):
        matched.add("question")
    for cue in matched:
        result["g:" + cue] = 4.0
    for first in sorted(matched):
        for second in sorted(matched):
            if first < second:
                result["g:" + first + "+" + second] = 2.0
    return result


@dataclass(frozen=True, slots=True)
class CorrectionAssessment:
    flagged: bool
    score: float
    classifier: str
    artifact_sha256: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "flagged": self.flagged,
            "score": round(self.score, 6),
            "classifier": self.classifier,
            "artifact_sha256": self.artifact_sha256,
            "verified_fault": False,
            "training_eligible": False,
        }


def score(text: str, artifact: dict[str, Any]) -> float:
    weights = artifact["weights"]
    seen = {
        key: value
        for key, value in (
            features_v3(text)
            if artifact.get("feature_profile") == "discourse-v3"
            else features(text)
        ).items()
        if key in weights
    }
    norm = math.sqrt(sum(v * v for v in seen.values()))
    margin = artifact["intercept"] + (
        sum(weights[k] * v for k, v in seen.items()) / norm if norm else 0
    )
    return 1 / (1 + math.exp(-max(-60.0, min(60.0, margin))))


@lru_cache(maxsize=1)
def _load() -> tuple[dict[str, Any], str] | None:
    if _QUALIFIED_ARTIFACT_SHA256 is None:
        return None
    try:
        raw = gzip.decompress(files("potbot.controller").joinpath(_ARTIFACT).read_bytes())
        digest = hashlib.sha256(raw).hexdigest()
        if digest != _QUALIFIED_ARTIFACT_SHA256:
            return None
        obj = json.loads(raw)
        if obj["schema"] != "potbot-steering-correction-v1" or obj["threshold"] != _V4_THRESHOLD:
            return None
        if obj["qualified"] is not True:
            return None
        return obj, digest
    except (OSError, ValueError, KeyError, TypeError):
        return None


# Only direct owner correction phrasing; prefer abstention over inferring fault.
_EXPLICIT = re.compile(
    r"\b(?:"
    r"(?:your|that|the previous|your earlier|your previous) (?:reasoning|conclusion|assumption|decision|inference|interpretation|assessment|diagnosis|judgement|judgment|claim|answer) (?:is|was) (?:wrong|incorrect|flawed|mistaken|false|inaccurate|invalid|erroneous|unsupported)|"
    r"you (?:incorrectly|wrongly) (?:assumed|concluded|inferred|decided|interpreted)|"
    r"you (?:misread|misinterpreted|misunderstood) (?:the|my|what)|"
    r"you (?:missed|overlooked|ignored) (?:my|the|a) (?:prior |previous |explicit |original )?(?:requirement|constraint|instruction|evidence)|"
    r"you (?:chose|selected|used) the wrong (?:model|tool|source|assumption|option|approach)|"
    r"you (?:did not|didn.t) follow my (?:original |prior )?(?:instruction|requirement)|"
    r"you (?:reached|drew|made) (?:a |the )?(?:wrong|incorrect|mistaken|flawed|invalid) (?:conclusion|inference|decision)|"
    r"(?:i am|i'm|i need to) correct(?:ing)? your (?:reasoning|conclusion|assumption|decision|inference|interpretation|assessment|answer)|"
    r"that(?:'s| is| was) not what i (?:said|asked|meant)|"
    r"you(?:'ve| have) (?:got .* wrong|made an incorrect inference|confused the .* with)|"
    r"your (?:decision|reasoning|claim|assumption) (?:ignored|contradicts|is contradicted by) "
    r"(?:the |my |a )?(?:evidence|requirement|constraint|receipt)"
    r")\b",
    re.I,
)
_NOT_ASSERTED = re.compile(
    r"\b(?:not correcting|rather than correcting|not a correction|don't think|do not think|"
    r"hypothetical|example (?:of|says|describes|illustrates)|if (?:your|that|the previous)|"
    r"whether|could|might|maybe|would|can you (?:check|verify|explain))\b",
    re.I,
)


def assess_correction(unquoted_text: str) -> CorrectionAssessment:
    """Accept bounded, quote-masked text only; a missing candidate fails conservatively."""
    if not unquoted_text.strip():
        return CorrectionAssessment(False, 0.0, "quoted-or-empty", None)
    model = _load()
    if model is None:
        flagged = bool(_EXPLICIT.search(unquoted_text)) and not (
            _NOT_ASSERTED.search(unquoted_text) or unquoted_text.rstrip().endswith("?")
        )
        return CorrectionAssessment(flagged, float(flagged), "explicit-correction-fallback", None)
    artifact, digest = model
    probability = score(unquoted_text, artifact)
    return CorrectionAssessment(
        probability >= _V4_THRESHOLD, probability, "learned-correction-v4", digest
    )
