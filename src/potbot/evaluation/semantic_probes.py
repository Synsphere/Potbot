"""Versioned advisory semantic judgement and public mnemonic diversity cases."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from potbot.evaluation.paraphrase_probes import ParaphraseCase, normalize, parse_answer

RELATIONS = ("equivalent", "forward_only", "reverse_only", "contradiction", "neither")
ENTAILMENT = "potbot-entailment-v1"
DIVERSITY = "potbot-bytefables-diversity-v1"
# Each row: A, equivalent B, weaker B, stronger B, incompatible B, compatible but
# independent B. These are authored controls, not independently validated NLI.
_ROWS = {
    "simple": (
        ("Ada repaired the clock.", "Ada fixed the clock.", "Someone repaired the clock.", "Ada repaired the clock on Monday.", "Ada did not repair the clock.", "Ada owns a bicycle."),
        ("Basil lent Cora a book.", "Cora borrowed a book from Basil.", "Basil lent someone a book.", "Basil lent Cora a red book.", "Basil did not lend Cora a book.", "Cora bought a lamp."),
        ("Dara found the key.", "The key was found by Dara.", "Someone found the key.", "Dara found the key under a rug.", "Dara did not find the key.", "Dara likes apples."),
        ("Fern painted the gate.", "The gate was painted by Fern.", "Someone painted the gate.", "Fern painted the gate blue.", "Fern did not paint the gate.", "Fern has a radio."),
        ("Hugo unlocked the cabinet.", "The cabinet was unlocked by Hugo.", "Someone unlocked the cabinet.", "Hugo unlocked the cabinet with a brass key.", "Hugo did not unlock the cabinet.", "Hugo walks to work."),
        ("Gwen washed the cup.", "The cup was washed by Gwen.", "Someone washed the cup.", "Gwen washed the cup with soap.", "Gwen did not wash the cup.", "Gwen wears glasses."),
    ),
    "standard": (
        ("At least five crates arrived.", "Five or more crates arrived.", "At least three crates arrived.", "At least seven crates arrived.", "Fewer than five crates arrived.", "The crates were green."),
        ("Ada left before Basil arrived.", "Basil arrived after Ada left.", "Ada left.", "Ada left at noon before Basil arrived.", "Ada did not leave before Basil arrived.", "Cora stayed home."),
        ("Cora is permitted to inspect the clock.", "Cora has permission to inspect the clock.", "Someone is permitted to inspect the clock.", "Cora is permitted to inspect the clock and is permitted to repair the clock.", "Cora is not permitted to inspect the clock.", "The clock is old."),
        ("Exactly four lamps were sold.", "Four lamps were sold, no more and no fewer.", "At least four lamps were sold.", "Exactly four blue lamps and no other lamps were sold.", "Exactly three lamps were sold.", "The shop opened early."),
        ("Fern finished the report before lunch.", "Before lunch, Fern completed the report.", "Fern completed the report.", "Fern completed the report at eleven before lunch.", "Fern did not finish the report before lunch.", "Fern ordered coffee."),
        ("All six boxes are empty.", "Every one of the six boxes is empty.", "At least one box is empty.", "All six boxes are empty and wooden.", "At least one of the six boxes is not empty.", "The boxes are in a room."),
    ),
    "complex": (
        ("Ada reported that Basil might have lost the key.", "According to Ada, Basil may have lost the key.", "Ada made a report.", "Ada reported on Monday that Basil might have lost the key.", "Ada did not report that Basil might have lost the key.", "Basil has a bicycle."),
        ("If the alarm sounds, Cora will leave.", "Cora will leave if the alarm sounds.", "If the alarm sounds and the light flashes, Cora will leave.", "Cora will leave if either the alarm sounds or the light flashes.", "The alarm will sound and Cora will not leave.", "The alarm is red."),
        ("All the crates except the blue one were opened.", "Every crate other than the blue one was opened, and the blue one was not.", "The blue crate was not opened.", "All the crates except the blue one were opened by Ada.", "The blue crate was opened.", "The blue crate is wooden."),
        ("Dara denied that Fern had signed the contract.", "Dara said it was not true that Fern had signed the contract.", "Dara made a denial.", "Dara denied in writing that Fern had signed the contract.", "Dara did not deny that Fern had signed the contract.", "Fern lives nearby."),
        ("If the tank is empty, the pump stops.", "The pump stops if the tank is empty.", "If the tank is empty and the valve is open, the pump stops.", "The pump stops if the tank is empty or the valve is closed.", "The tank is empty and the pump does not stop.", "The pump is heavy."),
        ("Neither of the two doors was locked.", "Both of the two doors were unlocked.", "At least one of the two doors was unlocked.", "Both of the two doors were unlocked and open.", "One of the two doors was locked.", "The doors are green."),
    ),
}


@dataclass(frozen=True, slots=True)
class EntailmentCase:
    case_id: str
    category: str
    source: str
    candidate: str
    relation: str
    prompt: str
    mode: str = "entailment"
    answer_key: str = "relation"

    def outcome(self, reply: str | None) -> str:
        value = parse_answer(reply, self.answer_key)
        if value not in (*RELATIONS, "uncertain"):
            return "invalid_format"
        if value == "uncertain":
            return "needs_review"
        return "correct" if value == self.relation else "meaning_changed"


def entailment_cases(tier: str, split: str) -> tuple[EntailmentCase, ...]:
    if tier not in _ROWS or split not in ("screen", "extended"):
        raise ValueError("Unknown entailment tier/split")
    result = []
    indices = range(3) if split == "screen" else range(3, 6)
    for i in indices:
        source, *alternatives = _ROWS[tier][i]
        for relation, candidate in zip(RELATIONS, alternatives, strict=True):
            cid = f"nli-{tier}-{i}-{relation}"
            # Case ID/gold never appears in the prompt. No extra world facts.
            prompt = (
                "Compare propositions A and B, in the same situation and time. "
                "Use only their stated meaning. equivalent: both imply each other; "
                "forward_only: A implies B but not vice versa; reverse_only: B implies A but not vice versa; "
                "contradiction: they cannot both be true; neither: compatible but neither implies the other. "
                "Use uncertain if ambiguous. Return only JSON with string field relation.\n"
                f"A: {source}\nB: {candidate}"
            )
            result.append(EntailmentCase(cid, f"family-{i}", source, candidate, relation, prompt))
    # Avoid presenting predictable blocks of answer classes.
    return tuple(sorted(result, key=lambda c: hashlib.sha256(c.case_id.encode()).digest()))


def diversity_cases(bank: dict, split: str, unit: str) -> tuple[ParaphraseCase, ...]:
    if bank.get("schema") != "BFL-paraphrase-bank/1" or bank.get("sourceRun") != 51981473040:
        raise ValueError("Expected public ByteFables fixture bank")
    if split not in ("screen", "extended") or unit not in ("clause", "story"):
        raise ValueError("Invalid diversity split/unit")
    expected = {"compact23": "b1ad50b6012e86e34be2640263f71c61072343097f49f2694a95c284a7f5b117", "control24": "d8aea10c8e67c51ca2d93856163b9d1270f8feb7618b03d13b8765cd726d8881"}
    if bank.get("sourceGenomes") != expected:
        raise ValueError("Wrong frozen genome IDs")
    groups = bank.get("groups")
    if not isinstance(groups, list) or len(groups) != 32:
        raise ValueError("Expected 32 matched groups")
    strategies = ("Use natural alternative wording.", "Prefer different vocabulary where appropriate.", "Prefer different grammatical structure where appropriate.")
    result = []
    seen, ids = set(), set()
    counts = {"screen": 0, "holdout": 0}
    for group in groups:
        gid, kind, stories = group["groupId"], group["split"], group["stories"]
        if not isinstance(gid, str) or len(gid) != 24 or any(c not in "0123456789abcdef" for c in gid) or gid in ids or kind not in counts:
            raise ValueError("Invalid group identity")
        ids.add(gid)
        counts[kind] += 1
        if not isinstance(stories, list) or len(stories) != 2 or {s["codec"] for s in stories} != set(expected):
            raise ValueError("Invalid codec pair")
        for story in stories:
            codec = story["codec"]
            for key in ("clause", "story"):
                source = story[key]
                if not isinstance(source, str) or len(source) > 2048 or not normalize(source) or normalize(source) in seen:
                    raise ValueError("Invalid or duplicate source")
                seen.add(normalize(source))
            if kind != ("screen" if split == "screen" else "holdout"):
                continue
            source = story[unit]
            for j, strategy in enumerate(strategies):
                prompt = ("Rewrite without adding or dropping information. Preserve participants, actions, "
                          "negation, quantities and event order. " + strategy +
                          ' Return only JSON with one string field "paraphrase".\nSource: ' + source)
                result.append(ParaphraseCase(f"bf-{gid}-{codec}-{unit}-{j}", "generation", f"{codec}-{unit}", source, (), (), prompt))
    if counts != {"screen": 8, "holdout": 24}:
        raise ValueError("Wrong split sizes")
    return tuple(result)
