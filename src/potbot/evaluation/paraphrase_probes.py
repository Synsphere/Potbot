"""Controlled public paraphrase fixtures. Novel text needs independent review."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

TIERS = ("simple", "standard", "complex")
SCHEMA = "potbot-paraphrase-screen-v1"
_NAMES = ("Ada", "Basil", "Cora", "Dara", "Evan", "Fern", "Gwen", "Hugo")
_OBJECTS = ("lantern", "clock", "bicycle", "camera", "radio", "kettle", "compass", "violin")
OUTCOMES = ("correct", "meaning_changed", "copied", "invalid_format", "needs_review")


def normalize(value: str) -> str:
    return " ".join(value.casefold().split()).removesuffix(".")


def parse_answer(value: str | None, key: str) -> str | None:
    if not isinstance(value, str) or len(value) > 8192:
        return None

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out: dict[str, object] = {}
        for name, item in pairs:
            if name in out:
                raise ValueError("Duplicate field")
            out[name] = item
        return out

    try:
        obj = json.loads(value, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict) or set(obj) != {key}:
        return None
    item = obj[key]
    if not isinstance(item, str) or not item.strip() or len(item) > 512:
        return None
    return item


@dataclass(frozen=True, slots=True)
class ParaphraseCase:
    case_id: str
    mode: str
    category: str
    source: str
    positives: tuple[str, ...]
    negatives: tuple[str, ...]
    prompt: str
    choice: str = ""

    @property
    def answer_key(self) -> str:
        return "paraphrase" if self.mode == "generation" else "choice"

    def outcome(self, reply: str | None) -> str:
        value = parse_answer(reply, self.answer_key)
        if value is None:
            return "invalid_format"
        if self.mode == "recognition":
            if value not in ("A", "B", "C", "D"):
                return "invalid_format"
            return "correct" if value == self.choice else "meaning_changed"
        norm = normalize(value)
        if norm == normalize(self.source):
            return "copied"
        if norm in {normalize(p) for p in self.positives}:
            return "correct"
        if norm in {normalize(p) for p in self.negatives}:
            return "meaning_changed"
        return "needs_review"


def _family(level: str, index: int) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    seed = hashlib.sha256(f"{SCHEMA}|{level}|{index}".encode()).digest()
    a = _NAMES[seed[0] % len(_NAMES)]
    b = _NAMES[(seed[0] + 1 + seed[1] % (len(_NAMES) - 1)) % len(_NAMES)]
    x = _OBJECTS[seed[2] % len(_OBJECTS)]
    n = 2 + seed[3] % 8
    kind = index % 3
    if level == "simple":
        if kind == 0:
            return (
                "lexical", f"{a} repaired the {x}.",
                (f"{a} fixed the {x}.", f"The {x} was repaired by {a}.",
                 f"The {x} was fixed by {a}."),
                (f"{a} replaced the {x}.", f"{b} repaired the {x}.", f"{a} broke the {x}."),
            )
        if kind == 1:
            return (
                "role_direction", f"{a} lent {b} the {x}.",
                (f"{b} borrowed the {x} from {a}.", f"{a} lent the {x} to {b}.",
                 f"The {x} was lent to {b} by {a}."),
                (f"{b} lent {a} the {x}.", f"{a} gave {b} the {x}.",
                 f"{b} bought the {x} from {a}."),
            )
        return (
            "negation", f"{a} did not find the {x}.",
            (f"{a} failed to find the {x}.", f"{a} was unsuccessful in finding the {x}.",
             f"The {x} was not found by {a}."),
            (f"{a} found the {x}.", f"{a} did not lose the {x}.",
             f"{b} did not find the {x}."),
        )
    if level == "standard":
        if kind == 0:
            return (
                "quantity", f"{a} needs at least {n} batteries.",
                (f"{a} needs {n} or more batteries.", f"{a} requires a minimum of {n} batteries.",
                 f"{a} requires at least {n} batteries."),
                (f"{a} needs exactly {n} batteries.", f"{a} needs at most {n} batteries.",
                 f"{a} needs at least {n + 1} batteries."),
            )
        if kind == 1:
            return (
                "event_order", f"{a} cleaned the {x} before {b} tested it.",
                (f"After {a} cleaned the {x}, {b} tested it.",
                 f"{b} tested the {x} after {a} cleaned it.",
                 f"Before {b} tested the {x}, {a} cleaned it."),
                (f"{b} tested the {x} before {a} cleaned it.",
                 f"{a} cleaned and tested the {x}.", f"{a} tested the {x} after {b} cleaned it."),
            )
        return (
            "modality", f"{a} may inspect the {x}, but is not required to.",
            (f"{a} is allowed to inspect the {x}, but need not do so.",
             f"Inspecting the {x} is optional for {a}.",
             f"{a} has permission, but no obligation, to inspect the {x}."),
            (f"{a} must inspect the {x}.", f"{a} must not inspect the {x}.",
             f"{b} may inspect the {x}, but is not required to."),
        )
    if kind == 0:
        return (
            "conditional", f"{a} will open the cabinet only if {b} returns the {x}.",
            (f"{b} returning the {x} is necessary for {a} to open the cabinet.",
             f"Unless {b} returns the {x}, {a} will not open the cabinet.",
             f"{a} will not open the cabinet without {b} returning the {x}."),
            (f"If {b} returns the {x}, {a} will open the cabinet.",
             f"{a} will open the cabinet whether or not {b} returns the {x}.",
             f"{b} will open the cabinet only if {a} returns the {x}."),
        )
    if kind == 1:
        return (
            "attribution", f"{a} reported that {b} might have lost the {x}.",
            (f"According to {a}, {b} may have lost the {x}.",
             f"{a} said it was possible that {b} had lost the {x}.",
             f"{a} stated that {b} could have lost the {x}."),
            (f"{b} definitely lost the {x}.", f"{b} reported that {a} might have lost the {x}.",
             f"{a} reported that {b} had definitely lost the {x}."),
        )
    return (
        "scope_exception", f"All {n} crates except the blue one were inspected by {a}.",
        (f"{a} inspected every one of the {n} crates other than the blue crate.",
         f"Of the {n} crates, {a} inspected all but the blue one.",
         f"The blue crate was the only one of the {n} crates not inspected by {a}."),
        (f"{a} inspected all {n} crates.", f"{a} inspected only the blue crate.",
         f"{b} inspected all {n} crates except the blue one."),
    )


def cases(tier: str, split: str) -> tuple[ParaphraseCase, ...]:
    if tier not in TIERS or split not in ("screen", "extended"):
        raise ValueError("Unknown paraphrase tier/split")
    result = []
    # Deterministically deduplicate source texts across both splits, not just IDs.
    seen: set[str] = set()
    groups = []
    for i in range(4096):
        family = _family(tier, i)
        if family[1] in seen:
            continue
        seen.add(family[1])
        groups.append(family)
        if len(groups) == 42:
            break
    if len(groups) != 42:
        raise ValueError("Insufficient unique fixture sources")
    indices = range(6) if split == "screen" else range(6, 42)
    for i in indices:
        category, source, positives, negatives = groups[i]
        generation = (
            "Rewrite the sentence using different words or syntax without changing meaning. "
            "Preserve roles, entities, quantities, negation, modality, attribution and order. "
            'Do not explain. Return only JSON with one string field "paraphrase".\nSentence: '
            + source
        )
        result.append(ParaphraseCase(f"{tier}-{i:02d}-gen", "generation", category, source,
                                     positives, negatives, generation))
        options = [positives[i % len(positives)], *negatives]
        shift = i % 4
        options = options[shift:] + options[:shift]
        choice = "ABCD"[(-shift) % 4]
        recognition = (
            "Select the only sentence with equivalent meaning, not merely similar words. "
            'Return only JSON with one string field "choice" (A, B, C or D).\nSource: '
            + source + "\n"
            + "\n".join(f"{label}: {option}" for label, option in zip("ABCD", options, strict=True))
        )
        result.append(ParaphraseCase(f"{tier}-{i:02d}-rec", "recognition", category, source,
                                     positives, negatives, recognition, choice))
    return tuple(result)
