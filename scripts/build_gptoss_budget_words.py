"""Generate the deliberately conservative ASCII-word table from exact o200k ranks.

Run with a local o200k_base.tiktoken file from the official published tokenizer.
No networking, prompts, or inference. All ambiguous overlapping BPE ties are
excluded: only words provably merging to one token receive a discount.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import re
from pathlib import Path

SOURCE_SHA = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
WORD = re.compile(rb" ?(?:[A-Z]?[a-z]+|[A-Z]+)\Z")


def merges_to_one(word: bytes, ranks: dict[bytes, int]) -> bool:
    parts = [bytes([byte]) for byte in word]
    while len(parts) > 1:
        available = [
            (ranks[a + b], i)
            for i, (a, b) in enumerate(zip(parts, parts[1:], strict=False))
            if a + b in ranks
        ]
        if not available:
            return False
        first = min(rank for rank, _ in available)
        tied = [i for rank, i in available if rank == first]
        # Disjoint ties commute. Overlapping ties are deliberately not counted.
        if any(b == a + 1 for a, b in zip(tied, tied[1:], strict=False)):
            return False
        for i in reversed(tied):
            parts[i : i + 2] = [parts[i] + parts[i + 1]]
    return True


def build(source: Path) -> bytes:
    with source.open("rb") as stream:
        data = stream.read(8 * 1024 * 1024 + 1)
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA:
        raise ValueError("Unexpected o200k_base vocabulary digest")
    ranks = {
        base64.b64decode(token, validate=True): int(rank)
        for token, rank in (line.split() for line in data.splitlines())
    }
    if len(ranks) != 199998 or set(ranks.values()) != set(range(199998)):
        raise ValueError("Unexpected vocabulary ranks")
    words = sorted(
        token
        for token in ranks
        if 2 <= len(token) <= 128 and WORD.fullmatch(token) and merges_to_one(token, ranks)
    )
    return b"\n".join(words) + b"\n"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    raw = build(args.source)
    args.output.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
    print(len(raw.splitlines()), len(raw), hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
