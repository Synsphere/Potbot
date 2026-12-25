#!/usr/bin/python3 -I
"""Sealed CPU-only StemLab metadata worker. No network, models or output files."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

EXECUTABLE = "/usr/local/libexec/potbot-stemlab-metadata"
OPERATION = "syn://thing/potbot-stemlab-metadata-v1"
REQUEST = "syn://type/potbot-stemlab-metadata-request-v1"
RESULT = "syn://type/potbot-stemlab-metadata-result-v1"
MAX_SOURCE = 256 * 1024**2
WIRE_LIMIT = 16_000


def validate_request(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != {"path", "source_sha256"}:
        raise ValueError("Metadata requires an exact relative source and digest")
    path, digest = value["path"], value["source_sha256"]
    if (
        not isinstance(path, str)
        or not 1 <= len(path) <= 512
        or any(ord(c) < 32 for c in path)
        or "\\" in path
        or ":" in path
        or path.startswith("/")
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
    ):
        raise ValueError("Invalid confined metadata source")
    return value


def _open_source(home: Path, relative: str) -> int:
    # Traverse each directory descriptor, never resolving an attacker-controlled link.
    fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = relative.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)


def execute_request(value: Any, *, home: Path) -> dict[str, Any]:
    from stemlab import __version__
    from stemlab.audio import audio_info

    value = validate_request(value)
    if sys.platform != "linux":
        raise ValueError("The native metadata worker requires Linux")
    with os.fdopen(_open_source(home, value["path"]), "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_SOURCE
        ):
            raise ValueError("Source must be a bounded physical audio file")
        digest = hashlib.sha256()
        consumed = 0
        while block := source.read(1024**2):
            consumed += len(block)
            if consumed > before.st_size:
                raise ValueError("Source changed during verification")
            digest.update(block)
        if digest.hexdigest() != value["source_sha256"] or consumed != before.st_size:
            raise ValueError("Source differs from the admitted digest")
        info = audio_info(Path(f"/proc/self/fd/{source.fileno()}"))
        after = os.fstat(source.fileno())
        if (
            before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or not 0 < info["duration_seconds"] <= 600
            or not 1 <= info["num_channels"] <= 2
            or not 8000 <= info["sample_rate"] <= 96000
        ):
            raise ValueError("Source changed or exceeds the metadata profile")
    return {
        "schema": "potbot.stemlab-metadata/1",
        "stemlab_version": __version__,
        "source_sha256": digest.hexdigest(),
        "audio": info,
    }


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate request field")
    return result


def main() -> int:
    try:
        if len(sys.argv) != 1:
            raise ValueError("Metadata worker accepts no arguments")
        raw = sys.stdin.buffer.read(WIRE_LIMIT + 1)
        if len(raw) > WIRE_LIMIT:
            raise ValueError("Oversized request")
        wire = json.loads(
            raw,
            object_pairs_hook=_unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Invalid constant")),
        )
        if (
            not isinstance(wire, dict)
            or set(wire) != {"schema_version", "operation_ref", "input", "invocation_id"}
            or type(wire["schema_version"]) is not int
            or wire["schema_version"] != 1
            or wire["operation_ref"] != OPERATION
            or str(UUID(wire["invocation_id"])) != wire["invocation_id"]
            or not isinstance(wire["input"], dict)
            or set(wire["input"]) != {"type_ref", "value"}
            or wire["input"]["type_ref"] != REQUEST
        ):
            raise ValueError("Wrong typed invocation")
        value = execute_request(wire["input"]["value"], home=Path.cwd())
        response = json.dumps(
            {"schema_version": 1, "type_ref": RESULT, "value": value},
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        if len(response) > WIRE_LIMIT:
            raise ValueError("Oversized metadata result")
    except (ImportError, OSError, ValueError, KeyError, TypeError, RecursionError, RuntimeError):
        print("StemLab metadata unavailable or request rejected", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
