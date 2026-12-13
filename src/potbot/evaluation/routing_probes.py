"""Synthetic routing probes. Neither repository contents nor user input enter the suite."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.models.providers import ProviderAPIError
from potbot.models.providers.protocols import parse_json

SUITE = "routing-mixed-v2"
LEVELS = ("simple", "standard", "complex")
ROLES = ("reasoning", "coding")


def difficulty(text: str) -> str:
    """Estimate complexity locally without recording the query."""
    words = text.casefold().split()
    steps = sum(
        word.strip(".,:") in {"then", "also", "compare", "explain", "verify", "test", "and"}
        for word in words
    )
    if len(words) > 100 or steps >= 3 or text.count("\n") >= 8 or "```" in text:
        return "complex"
    if len(words) > 18 or steps or text.count("?") > 1:
        return "standard"
    return "simple"


@dataclass(frozen=True, slots=True)
class Probe:
    prompt: str
    expected: int
    structured: dict[str, str | int] | None = None

    def accepts(self, reply: str) -> bool:
        value = reply.strip()
        if self.structured is not None:
            try:
                obj = parse_json(value)
                return json.dumps(obj, sort_keys=True) == json.dumps(
                    self.structured, sort_keys=True
                )
            except (ProviderAPIError, RecursionError):
                return False
        return bool(re.fullmatch(r"0|[1-9][0-9]{0,2}", value)) and int(value) == self.expected


@lru_cache(maxsize=100)
def sample_size(target: int) -> int:
    # Freeze the horizon before collecting data. No finite sample can establish
    # 100% reliability. Lower targets still require multiple distinct inputs.
    if target == 100:
        return 0
    # Pick the shortest horizon that can tolerate at least one wrong answer.
    return max(12, next(n for n in range(1, 577) if _wilson_lower(n - 1, n) >= target / 100))


def probe(role: str, level: str, index: int) -> Probe:
    """Each four-case block has fresh operands. References are local computations.

    No generated code is run. The same index means the same task for every model.
    """
    if role not in ROLES or level not in LEVELS or not 0 <= index < 576:
        raise ValueError("Unknown routing probe")
    block, kind = divmod(index, 4)
    a = (block * 43 + 13) % 149 + 1
    b = (block * 7 + 3) % 13 + 2
    c = (block * 11 + 5) % 17 + 1
    if role == "coding":
        if level == "simple":
            cases = (
                (f"What is len(list(range({a}))) in Python?", a),
                (
                    f"Which integer replaces N in values[N] to get item number {a} counting from one?",
                    a - 1,
                ),
                (f"What does print({a} % {b}) output in Python?", a % b),
                (
                    f"Given prefix length {a}, which nonnegative N removes that prefix in text[N:]?",
                    a,
                ),
            )
        elif level == "standard":
            cases = (
                (
                    f"In Python, how many values are in range(1, {a + 1}, {b})?",
                    len(range(1, a + 1, b)),
                ),
                (f"What integer does Python print for print(({a} + {b}) // {c})?", (a + b) // c),
                (
                    f"How many elements remain after list(range({a}))[{c}::{b}]?",
                    len(range(a)[c::b]),
                ),
                (f"In Python, what is the value of ({a} & {b}) | {c}?", (a & b) | c),
            )
        else:
            cases = (
                (
                    f"How many elements are in [i for i in range({a}) if i % {b} != 0 and i % {c} == 0]?",
                    sum(i % b != 0 and i % c == 0 for i in range(a)),
                ),
                (f"In Python, what is sum(range(0,{a},{b})) % {c}?", sum(range(0, a, b)) % c),
                (
                    f"What is len({{(i * {b}) % {c} for i in range({a})}}) in Python?",
                    len({(i * b) % c for i in range(a)}),
                ),
                (
                    f"What is the last value in sorted([i ^ {b} for i in range({a})])?",
                    max(i ^ b for i in range(a)),
                ),
            )
    elif level == "simple":
        cases = (
            (f"A bag has {a} coins. Add {b}. How many now?", a + b),
            (f"What is the maximum of {b} and {a}?", max(a, b)),
            (f"A queue has {a + b} people. {b} leave. How many remain?", a),
            (f"How many minutes after midnight is 0{a // 60}:{a % 60:02d}?", a),
        )
    elif level == "standard":
        cases = (
            (
                f"Pack {a} items into boxes of capacity {b}. What is the minimum number of boxes?",
                (a + b - 1) // b,
            ),
            (
                f"You have {a} tickets, receive {c}, then give away as many full sets of {b} as possible. How many remain?",
                (a + c) % b,
            ),
            (
                f"What is the middle number when ordering {a}, {b}, {c} from low to high?",
                sorted([a, b, c])[1],
            ),
            (
                f"Starting at minute {a}, a trip takes {b} minutes plus a {c} minute stop. At what minute does it end?",
                a + b + c,
            ),
        )
    else:
        cases = (
            (
                f"Between 1 and {a} inclusive, how many numbers are multiples of {b} but not of {c}?",
                sum(i % b == 0 and i % c != 0 for i in range(1, a + 1)),
            ),
            (
                f"A clock shows {a % 24}:00. After {b} shifts of {c} hours, what hour does it show on a 24-hour clock? Use 0 for midnight.",
                (a + b * c) % 24,
            ),
            (
                f"Split {a + c} identical cards as evenly as possible between {b} players. How many get strictly more than the smallest hand?",
                (a + c) % b,
            ),
            (
                f"Two bells ring every {b} and {c} minutes. They ring together at zero. How many times do they ring together after zero through minute {a} inclusive?",
                sum(i % b == 0 and i % c == 0 for i in range(1, a + 1)),
            ),
        )
    question, answer = cases[kind]
    if kind == 3:
        if role == "coding":
            return Probe(
                question
                + '\nIn main.py replace the exact text "result = None" with an assignment of that integer literal to result using one space around =. Return ONLY a JSON object with string fields path, old and new.',
                answer,
                {"path": "main.py", "old": "result = None", "new": f"result = {answer}"},
            )
        return Probe(
            question + '\nReturn only a JSON object with a single integer field "answer".',
            answer,
            {"answer": answer},
        )
    return Probe(question + "\nReturn only the decimal integer, without explanation.", answer)
