"""Advisory reconstruction and repeat-generation controls; no human recall claims."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from itertools import permutations

from potbot.evaluation.paraphrase_probes import parse_answer
from potbot.evaluation.semantic_probes import RELATIONS, EntailmentCase, diversity_cases

NARRATIVE = "potbot-narrative-order-v1"
CALIBRATION = "potbot-evaluator-calibration-v1"
REPEAT = "potbot-bytefables-repeat-v1"
# Authored control families, disjoint from the earlier entailment templates.
# Each has a premise and the five relations in RELATIONS order.
_CAL = {
    "simple": (
        ("Nell bought a red scarf.", "Nell purchased a red scarf.", "Nell bought a scarf.", "Nell bought a red wool scarf.", "Nell did not buy a red scarf.", "Nell owns a hat."),
        ("The cup is completely full of water.", "The cup is filled to the brim with water.", "The cup contains water.", "The blue cup is completely full of water.", "The cup contains no water.", "The cup has a handle."),
        ("A dog chased the rabbit.", "The rabbit was chased by a dog.", "A dog chased an animal.", "A brown dog chased the rabbit.", "No dog chased the rabbit.", "The rabbit ate grass."),
        ("Leah closed the door.", "Leah shut the door.", "Someone closed the door.", "Leah closed the door at dusk.", "Leah did not close the door.", "Leah washed the dishes."),
        ("The parcel weighs exactly two kilograms.", "The parcel has a weight of precisely two kilograms.", "The parcel weighs less than three kilograms.", "The paper parcel weighs exactly two kilograms.", "The parcel weighs exactly three kilograms.", "The parcel is square."),
        ("The west gate is locked.", "The west gate is not unlocked.", "At least one gate is locked.", "The west gate and east gate are locked.", "The west gate is unlocked.", "The west gate is painted green."),
    ),
    "standard": (
        ("No one entered the room after noon.", "Nobody went into the room after noon.", "Mina did not enter the room after noon.", "No one entered the room at any time that day.", "Mina entered the room after noon.", "The room has two windows."),
        ("Exactly three of the ten bulbs work.", "Three of the ten bulbs work, no more and no fewer.", "At least one of the ten bulbs works.", "Exactly three of the ten bulbs work and all ten are new.", "Four of the ten bulbs work.", "All ten bulbs are white."),
        ("The guard is required to sign the log.", "The guard must sign the log.", "Someone is required to sign the log.", "The guard is required to sign the log and lock the cabinet.", "The guard is not required to sign the log.", "The log is on the desk."),
        ("Mara arrived after the bell rang.", "The bell rang before Mara arrived.", "Mara arrived.", "Mara arrived after the bell rang and before dusk.", "Mara did not arrive after the bell rang.", "Mara carried a basket."),
        ("Neither of the two lamps is lit.", "Both of the two lamps are unlit.", "At least one of the two lamps is unlit.", "Both of the two lamps are unlit and broken.", "One of the two lamps is lit.", "The two lamps are brass."),
        ("The tank contains at least ten litres.", "The tank contains ten litres or more.", "The tank contains at least five litres.", "The tank contains at least twelve litres.", "The tank contains less than ten litres.", "The tank is metal."),
    ),
    "complex": (
        ("If the button is pressed, the light turns on.", "The light turns on if the button is pressed.", "If the button is pressed and the lid is closed, the light turns on.", "If either the button is pressed or the lid is closed, the light turns on.", "The button is pressed and the light does not turn on.", "The button is round."),
        ("Ivo claimed that the train might be late.", "Ivo said it was possible that the train would be late.", "Ivo made a claim.", "Ivo claimed in writing that the train might be late.", "Ivo did not claim that the train might be late.", "The train has six carriages."),
        ("All six files other than the blue file were copied, and the blue file was not copied.", "Of the six files, only the blue file was not copied.", "The blue file was not copied.", "All six files other than the blue file were copied by Ivo, and the blue file was not copied.", "The blue file was copied.", "The files are in a folder."),
        ("The door opens only if the code is accepted.", "If the door opens, the code is accepted.", "If the door opens while the alarm rings, the code is accepted.", "If either the door opens or the alarm rings, the code is accepted.", "The door opens and the code is not accepted.", "The door is made of wood."),
        ("Tess denied that the vase had been stolen.", "Tess said it was not true that the vase had been stolen.", "Tess made a denial.", "Tess denied in writing that the vase had been stolen.", "Tess did not deny that the vase had been stolen.", "The vase is blue."),
        ("Exactly two of the four valves are open.", "Two of the four valves are open and the other two are closed.", "At least one of the four valves is open.", "Exactly two of the four valves are open and all four are new.", "Exactly three of the four valves are open.", "All four valves are metal."),
    ),
}


def calibration_cases(tier: str, split: str) -> tuple[EntailmentCase, ...]:
    if tier not in _CAL or split not in ("screen", "extended"):
        raise ValueError("Invalid calibration tier or split")
    indices = range(3) if split == "screen" else range(3, 6)
    result = []
    for i in indices:
        a, *bs = _CAL[tier][i]
        for relation, b in zip(RELATIONS, bs, strict=True):
            prompt = (
                "Compare A and B in the same situation and time, using only stated facts. "
                "Assume mentioned definite entities exist and are the same referents; "
                "binary states such as open/closed have no intermediate state. "
                "equivalent: both imply each other; forward_only: A implies B but not vice versa; "
                "reverse_only: B implies A but not vice versa; contradiction: cannot both be true; "
                "neither: compatible but neither implies the other. Use uncertain if ambiguous. "
                'Return only JSON with string field relation.\n'
                f"A: {a}\nB: {b}"
            )
            result.append(EntailmentCase(f"cal-{tier}-{i}-{relation}", f"family-{i}", a, b, relation, prompt))
    return tuple(sorted(result, key=lambda c: hashlib.sha256(c.case_id.encode()).digest()))


@dataclass(frozen=True, slots=True)
class OrderCase:
    case_id: str
    category: str
    source: str
    labels: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    prompt: str
    mode: str = "ordering"
    answer_key: str = "order"

    def valid_order(self, order: tuple[str, ...]) -> bool:
        if len(order) != len(self.labels) or set(order) != set(self.labels):
            return False
        return all(order.index(a) < order.index(b) for a, b in self.edges)

    def outcome(self, reply: str | None) -> str:
        value = parse_answer(reply, self.answer_key)
        if value == "uncertain":
            return "needs_review"
        if value is None:
            return "invalid_format"
        order = tuple(value.split())
        if len(order) != len(self.labels) or set(order) != set(self.labels):
            return "invalid_format"
        return "correct" if self.valid_order(order) else "meaning_changed"


# Each event is a neutral, independently identified action; only explicit
# temporal constraints count, not inferred commonsense order. Some admit ties.
_ORDER = {
    "simple": (
        ("Ada washed the cup|Ada dried the cup|Ada put the cup away", "Ada dried the cup after washing it, then put it away.", ((0,1),(1,2))),
        ("The bell rang|The gate opened|The cat slept", "The bell rang before the gate opened. Nothing fixes the cat's nap relative to either.", ((0,1),)),
        ("Cora read the letter|Cora sealed the letter|Cora posted the letter", "Cora read the letter before sealing it, and posted it after sealing it.", ((0,1),(1,2))),
        ("The snail crossed the path|The bat landed|The light switched off", "The bat landed after the snail crossed. The light switched off at an unspecified time.", ((0,1),)),
        ("Mina filled the jug|Mina carried the jug|Mina emptied the jug", "Mina emptied the jug after carrying it, which happened after filling it.", ((0,1),(1,2))),
        ("The radio played|The lamp lit|The clock chimed", "No relative timing is known for these events.", ()),
    ),
    "standard": (
        ("The inspector arrived|The engine started|The warning flashed|The engine stopped", "The warning flashed after the engine started and before it stopped. The inspector arrived before the warning.", ((1,2),(2,3),(0,2))),
        ("The dog barked|The door opened|The phone rang|The dog ran", "The dog barked before running. The door opened before the phone rang. No other relative times are known.", ((0,3),(1,2))),
        ("The package arrived|The box was opened|The item was inspected|The report was sent", "The box was opened after delivery; inspection came next, and the report was sent after inspection.", ((0,1),(1,2),(2,3))),
        ("The rain began|The flag fell|The parade ended|The camera clicked", "The flag fell after the rain began. The parade ended after the flag fell. The camera clicked before the parade ended.", ((0,1),(1,2),(3,2))),
        ("The lights dimmed|The curtain rose|The singer entered|The audience clapped", "The curtain rose after the lights dimmed and before the singer entered. The clapping was after the singer entered.", ((0,1),(1,2),(2,3))),
        ("The rabbit hid|The owl called|The fox stopped|The wind rose", "The owl called before the fox stopped. The rabbit hid before the fox stopped. The wind rose at an unspecified time.", ((1,2),(0,2))),
    ),
    "complex": (
        ("The alarm sounded|The engineer checked the panel|The valve opened|The pump stopped|The log was updated", "The alarm preceded the panel check. The valve opened only after that check. The pump stopped after the valve opened. The log was updated after the alarm, with no further timing known.", ((0,1),(1,2),(2,3),(0,4))),
        ("The parcel was packed|The invoice was printed|The truck arrived|The parcel was loaded|The truck departed", "Packing and invoice printing were both completed before loading. The truck arrived before loading and departed afterwards. No order among packing, printing and arrival is specified.", ((0,3),(1,3),(2,3),(3,4))),
        ("The bat found a key|The snail saw a gate|The gate opened|The cart moved|The bell rang", "The gate opened after the key was found and after the snail saw the gate. The cart moved after the gate opened; the bell rang before the cart moved. No other constraints are stated.", ((0,2),(1,2),(2,3),(4,3))),
        ("The lab received a sample|The sample was labelled|The machine warmed up|The test ran|The result was filed", "Labelling followed receipt. The test followed both labelling and warmup. Filing followed the test. The warmup has no specified timing relative to receipt or labelling.", ((0,1),(1,3),(2,3),(3,4))),
        ("The first message arrived|The second message arrived|The reply was sent|The alarm rang|The screen went dark", "The reply followed both messages. The alarm rang before the screen went dark; the reply also preceded the screen going dark. The first and second labels identify messages, not arrival order.", ((0,2),(1,2),(2,4),(3,4))),
        ("The door opened|The dog entered|The lamp failed|The spare lamp lit|The door closed", "The dog entered after the door opened and before the door closed. The spare lamp lit after the lamp failed. Nothing relates the two event chains.", ((0,1),(1,4),(2,3))),
    ),
}


def narrative_cases(tier: str, split: str) -> tuple[OrderCase, ...]:
    if tier not in _ORDER or split not in ("screen", "extended"):
        raise ValueError("Invalid narrative tier or split")
    result = []
    for i in (range(3) if split == "screen" else range(3, 6)):
        events, context, constraints = _ORDER[tier][i]
        events = events.split("|")
        indices = sorted(range(len(events)), key=lambda j: hashlib.sha256(f"order:{tier}:{i}:{j}".encode()).digest())
        labels = tuple("ABCDE"[:len(events)])
        mapping = dict(zip(indices, labels, strict=True))
        edges = tuple((mapping[a], mapping[b]) for a,b in constraints)
        listing = "\n".join(f"{mapping[j]}: {events[j]}" for j in indices)
        prompt = ("Give any ordering of ALL the labelled events consistent with the explicitly stated temporal constraints. "
                  "Unconstrained events may be placed in any order. Do not add commonsense constraints. "
                  'Return only JSON with string field order, a space-separated sequence of labels, or uncertain.\n'
                  f"Context: {context}\nEvents:\n{listing}")
        case = OrderCase(f"order-{tier}-{i}", "partial_order", context, labels, edges, prompt)
        if not any(case.valid_order(p) for p in permutations(labels)):
            raise ValueError("Cyclic narrative control")
        result.append(case)
    return tuple(result)


def repeat_cases(bank: dict, split: str, unit: str):
    # Use the natural wording strategy, with three independent requests to the
    # identical prompt. Preserve distinct trial IDs; not three independent texts.
    base = [c for c in diversity_cases(bank, split, unit) if c.case_id.endswith("-0")]
    return tuple(replace(c, case_id=f"{c.case_id}-repeat-{i}") for c in base for i in range(3))
