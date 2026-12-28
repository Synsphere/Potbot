"""Controlled lexical substitution judgements, not human recall predictions."""
from __future__ import annotations

import hashlib
from collections import Counter

from potbot.evaluation.semantic_probes import EntailmentCase, RELATIONS

LEXICAL = "potbot-contextual-lexical-v1"
REVERSE = dict(zip(RELATIONS, ("equivalent", "reverse_only", "forward_only", "contradiction", "neither"), strict=True))
# Each row has one contextual lexical change. Direction is A => B.
# Gold is authored under the stipulated ordinary reading of these sentences.
# Neither means compatible without entailment, NOT implausible or unlikely.
_ROWS = {
    "simple": (
        ("synonym", "equivalent", "Ada repaired the radio.", "Ada fixed the radio."),
        ("specificity", "forward_only", "Basil bought a poodle.", "Basil bought a dog."),
        ("specificity", "reverse_only", "Cora saw a bird.", "Cora saw a sparrow."),
        ("complement", "contradiction", "The light is on.", "The light is off."),
        ("homophone", "neither", "Dara saw a hare.", "Dara saw a hair."),
        ("synonym", "equivalent", "Fern purchased a lamp.", "Fern bought a lamp."),
        ("specificity", "forward_only", "Gwen picked a rose.", "Gwen picked a flower."),
        ("specificity", "reverse_only", "Hugo drives a vehicle.", "Hugo drives a van."),
        ("complement", "contradiction", "The switch is enabled.", "The switch is disabled."),
        ("homophone", "neither", "The visitor saw a plane.", "The visitor saw a plain."),
    ),
    "standard": (
        ("contextual_synonym", "equivalent", "The mechanic mended the broken fence.", "The mechanic repaired the broken fence."),
        ("directional_verb", "forward_only", "The surgeon amputated the damaged leg.", "The surgeon removed the damaged leg."),
        ("specificity", "reverse_only", "The caretaker cleaned a surface.", "The caretaker cleaned a countertop."),
        ("complement", "contradiction", "The same integer is even.", "The same integer is odd."),
        ("contextual_sense", "neither", "The student read a novel.", "The student wrote a novel."),
        ("contextual_synonym", "equivalent", "The archivist concealed the document.", "The archivist hid the document."),
        ("specificity", "forward_only", "The driver parked a minibus.", "The driver parked a vehicle."),
        ("directional_verb", "reverse_only", "The witness spoke during the meeting.", "The witness whispered during the meeting."),
        ("complement", "contradiction", "The number is positive.", "The number is negative."),
        ("homophone", "neither", "The tourist photographed a pier.", "The tourist photographed a peer."),
    ),
    "complex": (
        ("contextual_synonym", "equivalent", "The committee rescinded the order.", "The committee revoked the order."),
        ("quantifier", "forward_only", "Every crate was inspected.", "Some crate was inspected."),
        ("specificity", "reverse_only", "The witness identified a plant.", "The witness identified an orchid."),
        ("quantifier", "contradiction", "Exactly seven samples failed.", "Exactly eight samples failed."),
        ("related_not_equivalent", "neither", "The researcher analysed the report.", "The researcher summarised the report."),
        ("contextual_synonym", "equivalent", "The panel postponed the hearing.", "The panel deferred the hearing."),
        ("directional_verb", "forward_only", "The technician shattered a glass.", "The technician broke a glass."),
        ("specificity", "reverse_only", "The nurse administered a medication.", "The nurse administered an antibiotic."),
        ("quantifier", "contradiction", "At most four parcels arrived.", "At least five parcels arrived."),
        ("related_not_equivalent", "neither", "The officer inspected the vehicle.", "The officer photographed the vehicle."),
    ),
}
# Stipulate nonempty domain for the universal quantifier control. No other
# inferred facts are permitted; repeated definite references denote same entity.


def lexical_cases(tier: str, split: str) -> tuple[EntailmentCase, ...]:
    if tier not in _ROWS or split not in ("screen", "extended"):
        raise ValueError("Unknown lexical tier/split")
    indices = range(5) if split == "screen" else range(5, 10)
    result = []
    for i in indices:
        category, gold, a, b = _ROWS[tier][i]
        for direction, (source, candidate, relation) in enumerate(((a, b, gold), (b, a, REVERSE[gold]))):
            prompt = (
                "Compare A and B under their ordinary literal readings, in the same situation and time. "
                "Assume the mentioned collections are nonempty and definite references denote the same entity. "
                "Do not confuse related words or words that sound alike with equal meaning. "
                "equivalent: both imply each other; forward_only: A implies B but not vice versa; "
                "reverse_only: B implies A but not vice versa; contradiction: they cannot both be true; "
                "neither: compatible but neither implies the other. Use uncertain if ambiguous. "
                'Return only JSON with string field relation.\n'
                f"A: {source}\nB: {candidate}"
            )
            result.append(EntailmentCase(f"lex-{tier}-{i}-{direction}", category, source, candidate, relation, prompt))
    return tuple(sorted(result, key=lambda c: hashlib.sha256(c.case_id.encode()).digest()))


def lexical_diagnostics(probes: dict, grades: list[dict]) -> dict:
    """Pair-level direction consistency and category outcomes on all assigned cases."""
    rows = {g["case_id"]: g for g in grades}
    if len(rows) != len(grades) or not rows.keys() <= probes.keys():
        raise ValueError("Duplicate or unknown lexical grade")
    strata: dict = {}
    pairs: dict = {}
    for cid, case in probes.items():
        strata.setdefault(case.category, Counter())[rows.get(cid, {}).get("outcome", "unscored")] += 1
        pair, direction = cid.rsplit("-", 1)
        pairs.setdefault(pair, {})[direction] = rows.get(cid)
    both_correct = both_answered = consistent = 0
    for pair in pairs.values():
        a, b = pair["0"], pair["1"]
        if a and b and a["outcome"] == b["outcome"] == "correct":
            both_correct += 1
        if a and b and a.get("predicted_relation") in RELATIONS and b.get("predicted_relation") in RELATIONS:
            both_answered += 1
            consistent += REVERSE[a["predicted_relation"]] == b["predicted_relation"]
    return {"categories": {k: dict(v) for k, v in sorted(strata.items())},
            "pairs_planned": len(pairs), "pairs_both_correct": both_correct,
            "pairs_both_definite": both_answered, "pairs_direction_consistent": consistent,
            "warning": "Direction consistency is not correctness; authored semantic judgements are not human confusion probabilities."}
