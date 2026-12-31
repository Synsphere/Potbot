"""Explicit cache-disabled llama.cpp BENCHMARK profile, never a production migration."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = "potbot.llama-benchmark-cache-disabled/1"
ARGS = ("--cache-ram", "0", "--ctx-checkpoints", "0", "--no-cache-prompt")
_FLAGS = {
    "--cache-ram",
    "-cram",
    "--ctx-checkpoints",
    "-ctxcp",
    "--swa-checkpoints",
    "--cache-prompt",
    "--no-cache-prompt",
}
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_GROWTH = re.compile(
    r"prompt cache is enabled|context checkpoints enabled|created context checkpoint|"
    r"saving prompt (?:with length|to cache)|prompt cache save took|"
    r"idle slots will be saved to prompt cache|cache state:\s*[1-9]\d* prompts|"
    r"cache state:\s*\d+ prompts,\s*(?!0(?:\.0+)?\s+MiB)\d+(?:\.\d+)?\s+MiB",
    re.IGNORECASE,
)
_CACHE_OFF = "prompt cache is disabled"
_CHECKPOINTS_OFF = "context checkpoints disabled"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class BenchmarkCachePolicy:
    binary_sha256: str
    help_sha256: str

    @classmethod
    def parse(cls, raw: object) -> BenchmarkCachePolicy | None:
        if raw is None:
            return None
        if (
            not isinstance(raw, dict)
            or set(raw) != {"schema", "binary_sha256", "help_sha256"}
            or raw["schema"] != SCHEMA
            or any(
                type(raw[k]) is not str or not _HASH.fullmatch(raw[k])
                for k in ("binary_sha256", "help_sha256")
            )
        ):
            raise ValueError("Invalid exact benchmark cache policy")
        return cls(raw["binary_sha256"], raw["help_sha256"])

    def descriptor(self) -> dict[str, str]:
        return {
            "schema": SCHEMA,
            "binary_sha256": self.binary_sha256,
            "help_sha256": self.help_sha256,
        }

    def verify_binary(self, path: Path) -> None:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != self.binary_sha256:
                raise ValueError("Cache policy runtime binary changed")

    def verify_help(self, stdout: bytes, stderr: bytes, returncode: int) -> dict[str, Any]:
        if returncode != 0 or len(stdout) + len(stderr) > 262144:
            raise ValueError("Bounded native cache capability probe failed")
        digest = _sha(stdout + b"\0" + stderr)
        if digest != self.help_sha256:
            raise ValueError("Native cache capability help changed")
        text = (stdout + b"\n" + stderr).decode("utf-8", errors="strict")
        # Match option declarations, not a prose mention or unrelated option prefix.
        declarations = [
            re.split(r"\s{2,}", line.strip(), maxsplit=1)[0]
            for line in text.splitlines()
            if line.lstrip().startswith("-")
        ]

        def option(flag: str) -> bool:
            return any(
                re.search(r"(?<![\w-])" + re.escape(flag) + r"(?=[\s,]|$)", line)
                for line in declarations
            )

        if not all(
            option(flag) for flag in ("--cache-ram", "--ctx-checkpoints", "--no-cache-prompt")
        ):
            raise ValueError("Runtime does not declare every exact cache-disable option")
        return {
            "policy": self.descriptor(),
            "actual_help_sha256": digest,
            "supported_options": list(ARGS[::2]),
            "actual_returncode": returncode,
        }

    def command(self, argv: list[str]) -> list[str]:
        if any(arg.split("=", 1)[0] in _FLAGS for arg in argv):
            raise ValueError("Conflicting or duplicate benchmark cache options")
        return [*argv, *ARGS]

    @staticmethod
    def verify_wire(payload: Any) -> None:
        if not isinstance(payload, dict) or payload.get("cache_prompt") is not False:
            raise ValueError("Cache-disabled profile requires explicit wire cache_prompt:false")


class CacheLogGuard:
    """Incremental owned native logfile observation. Missing proof or growth fails closed."""

    def __init__(self, path: Path) -> None:
        self.path = path
        stat = path.stat()
        self.identity = (stat.st_dev, stat.st_ino)
        self.offset = 0
        self.pending = b""
        self.cache_off = self.checkpoints_off = False
        self.failed: str | None = None

    def check(self, *, require_startup: bool = True) -> dict[str, Any]:
        if self.failed is not None:
            raise ValueError(self.failed)
        try:
            return self._check(require_startup=require_startup)
        except (OSError, ValueError) as error:
            self.failed = str(error)
            raise

    def _check(self, *, require_startup: bool) -> dict[str, Any]:
        with self.path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            if (stat.st_dev, stat.st_ino) != self.identity or stat.st_size < self.offset:
                raise ValueError("Native cache proof log identity changed")
            stream.seek(self.offset)
            data = stream.read(8 * 1024**2 + 1)
            if len(data) > 8 * 1024**2:
                raise ValueError("Native cache proof observation exceeds bounded log interval")
            self.offset += len(data)
        combined = self.pending + data
        lines = combined.split(b"\n")
        self.pending = lines.pop()
        if len(self.pending) > 65536:
            raise ValueError("Native cache proof log line exceeds bound")
        # Include partial tail when checking negative evidence; positive proof must be complete.
        if _GROWTH.search(combined.decode("utf-8", errors="replace")):
            raise ValueError("Cache or context checkpoint growth observed in disabled benchmark")
        for line in lines:
            text = line.decode("utf-8", errors="replace").lower()
            self.cache_off |= _CACHE_OFF in text
            self.checkpoints_off |= _CHECKPOINTS_OFF in text
        if require_startup and not (self.cache_off and self.checkpoints_off):
            raise ValueError("Native cache/checkpoint disabled startup proof missing")
        return {
            "prompt_cache_disabled": self.cache_off,
            "context_checkpoints_disabled": self.checkpoints_off,
            "observed_log_bytes": self.offset,
            "growth_observed": False,
        }
