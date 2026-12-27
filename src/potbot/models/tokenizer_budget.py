"""Conservative, offline token budget for the reviewed GPT-OSS 20B deployment.

This is an upper bound, not a tokenization service. Only fully delimited ASCII
word pre-tokens proven to merge to exactly one ordinary token receive credit.
All other characters retain the existing one-token-per-UTF-8-byte bound.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import re
import zlib
from functools import lru_cache
from importlib.resources import files

# Exact reviewed tag: its 199,998 ordinary GPT-4o/O200k ranks, all 446,189
# merges and no-tools Harmony template were compared to the local GGUF.
GPTOSS_MODEL = "gpt-oss:20b"
GPTOSS_MANIFEST = "f38aa0c53da5f8c49d08c43a99df24ff53167fe68e24664a7777288e7656fdfe"
TABLE_SHA = "35cd8e48a3de56bd729514426b6aa1234947ab7bdec4b62c765591c464164923"
TABLE_SIZE = 782094
TABLE_COUNT = 105467
MAX_INPUT = 8192

# ASCII restriction makes the Unicode property branches of the reviewed
# gpt-4o pre-tokenizer unambiguous. Non-ASCII input is handled by byte fallback.
PRETOKEN = re.compile(
    r"[^\r\nA-Za-z0-9]?[A-Z]*[a-z]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?"
    r"|[^\r\nA-Za-z0-9]?[A-Z]+[a-z]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?"
    r"|[0-9]{1,3}| ?[^\sA-Za-z0-9]+[\r\n/]*|\s*[\r\n]+|\s+(?!\S)|\s+",
    re.ASCII,
)


@lru_cache(maxsize=1)
def _words() -> frozenset[str] | None:
    try:
        resource = files("potbot.models").joinpath("tokenizer_data", "gptoss_ascii_words.txt.gz")
        with resource.open("rb") as stream:
            packed = stream.read(TABLE_SIZE + 1)
        if len(packed) > TABLE_SIZE:
            return None
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
            raw = stream.read(TABLE_SIZE + 1)
        if len(raw) != TABLE_SIZE or hashlib.sha256(raw).hexdigest() != TABLE_SHA:
            return None
        words = frozenset(raw.decode("ascii").splitlines())
        return words if len(words) == TABLE_COUNT else None
    except (OSError, EOFError, ValueError, zlib.error):
        return None


def gptoss_text_upper_bound(text: str) -> int:
    """No inference, network, dynamic tokenizer, or content-dependent authority."""
    size = len(text.encode("utf-8"))
    if (
        size > MAX_INPUT
        or not text.isascii()
        or "<|" in text
        or "|>" in text
        or any((ord(c) < 32 and c not in "\r\n\t") or ord(c) == 127 for c in text)
    ):
        return size
    words = _words()
    if words is None:
        return size
    end = count = 0
    for match in PRETOKEN.finditer(text):
        if match.start() != end:
            return size
        piece = match.group()
        count += 1 if piece in words else len(piece)
        end = match.end()
    return count if end == len(text) else size


def is_reviewed_gptoss(model: str | None, manifest: str | None) -> bool:
    return model == GPTOSS_MODEL and manifest == GPTOSS_MANIFEST
