"""Small Python repairs with independent behavioral checks on bounded integer replies."""

import re
from collections.abc import Callable
from functools import partial

from potbot.evaluation.agentic_model_bench import RoleCase

# The third field is the scoring reference. Only the fourth field is used for routing.
_REPAIRS: tuple[tuple[str, str, int, Callable[[int], bool]], ...] = (
    (
        "seconds",
        "Fix seconds = total_seconds % N so the seconds field resets every minute.",
        60,
        lambda n: n > 0 and [x % n for x in (59, 60, 61, 125)] == [59, 0, 1, 5],
    ),
    (
        "percent",
        "Fix percent = (completed * N) // total to return a whole percentage, rounded down.",
        100,
        lambda n: [x * n // y for x, y in [(1, 3), (1, 2), (7, 7)]] == [33, 50, 100],
    ),
    (
        "position",
        "Fix names[row - N] so positive row numbers start at one.",
        1,
        lambda n: all(
            0 <= row - n < 3 and "abc"[row - n] == wanted
            for row, wanted in [(1, "a"), (2, "b"), (3, "c")]
        ),
    ),
    (
        "prefix",
        "Every key begins with 'tag:'. Fix value = key[N:] to remove that prefix.",
        4,
        lambda n: [key[n:] for key in ("tag:blue", "tag:", "tag:tag:x")] == ["blue", "", "tag:x"],
    ),
    (
        "pages",
        "Fix pages = (count + N) // 8 to round up to full pages, including zero for no items.",
        7,
        lambda n: all((i + n) // 8 == len(range(0, i, 8)) for i in range(26)),
    ),
    (
        "nibble",
        "Fix low = byte & N to retain only the lowest four bits of an unsigned byte.",
        15,
        lambda n: n <= 255 and all((x & n) == x % 16 for x in range(256)),
    ),
    (
        "hex",
        "Fix int(text, N) so unprefixed hexadecimal strings parse as base-sixteen numbers.",
        16,
        lambda n: 16 <= n <= 36 and [int(x, n) for x in ("0F", "10", "ff")] == [15, 16, 255],
    ),
    (
        "windows",
        "Fix range(len(xs) - N) to enumerate all starting indices of full width-5 windows.",
        4,
        lambda n: all(
            list(range(size - n)) == [i for i in range(size) if i + 5 <= size] for size in range(12)
        ),
    ),
    (
        "signed",
        "Fix x if x < 128 else x - N to decode unsigned bytes as signed two's complement.",
        256,
        lambda n: all(
            (x if x < 128 else x - n) == int.from_bytes(bytes([x]), signed=True) for x in range(256)
        ),
    ),
    (
        "shift",
        "Fix (word >> N) & 255 to extract the third byte from the least significant end "
        "of a 32-bit unsigned integer, counting the least significant byte as the first.",
        16,
        lambda n: all(
            (x >> n) & 255 == x.to_bytes(4, "little")[2]
            for x in (0x12345678, 0xFF00FF00, 0x00010000, 0xAB89CDEF)
        ),
    ),
    (
        "alignment",
        "Fix (offset + N) & ~31 to round nonnegative offsets up to a multiple of 32, "
        "keeping already aligned offsets unchanged.",
        31,
        lambda n: all(((i + n) & ~31) == -(-i // 32) * 32 for i in range(98)),
    ),
    (
        "clock",
        "A counter wraps modulo 256. Choose the positive bias N in "
        "((end - start + N) % 256) - N for signed deltas in the range -128 through 127.",
        128,
        lambda n: all(
            ((end - start + n) % 256) - n == delta
            for start, end, delta in ((255, 0, 1), (1, 255, -2), (0, 128, -128), (0, 127, 127))
        ),
    ),
)


def _verify(test: Callable[[int], bool], text: str) -> bool:
    value = text.strip()
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}", value):
        return False
    number = int(value)
    return number <= 256 and test(number)


def constant_repairs() -> tuple[tuple[RoleCase, ...], dict[str, Callable[[str], bool]]]:
    """Return development tasks and input-bound checks. No generated code is run."""
    cases = []
    checks: dict[str, Callable[[str], bool]] = {}
    for index, (name, task, reference, test) in enumerate(_REPAIRS):
        case = RoleCase(
            name,
            "coding",
            "Replace N in this Python 3.12 repair. Return only one decimal integer from 0 to 256. "
            + task,
            "exact_text",
            str(reference),
            "development",
            {"difficulty": ("simple", "standard", "complex")[index // 4]},
        )
        cases.append(case)
        checks[case.input_digest] = partial(_verify, test)
    return tuple(cases), checks
