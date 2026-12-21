"""Pinned GGUF LoRA inputs for the isolated native benchmark only."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import content_hash

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class SpecialistLora:
    path: Path
    bytes: int
    sha256: str
    base_sha256: str
    scale_milli: int

    @classmethod
    def for_model(cls, model: dict[str, Any]) -> SpecialistLora | None:
        if "lora" not in model:
            return None
        item = model["lora"]
        if (
            model.get("runtime") != "llama.cpp"
            or not isinstance(item, dict)
            or set(item) != {"path", "bytes", "sha256", "base_sha256", "scale_milli"}
            or not isinstance(item["path"], str)
            or not item["path"]
            or len(item["path"]) > 2048
            or type(item["bytes"]) is not int
            or not 8 <= item["bytes"] <= 4 * 1024**3
            or type(item["scale_milli"]) is not int
            or not 1 <= item["scale_milli"] <= 2000
            or not all(
                isinstance(item[key], str) and _DIGEST.fullmatch(item[key])
                for key in ("sha256", "base_sha256")
            )
            or item["base_sha256"] != model.get("weights_sha256")
        ):
            raise InvalidInputError("Invalid pinned llama.cpp specialist adapter")
        return cls(
            Path(item["path"]),
            item["bytes"],
            item["sha256"],
            item["base_sha256"],
            item["scale_milli"],
        )

    @property
    def identity(self) -> str:
        return content_hash(self.evidence())

    @property
    def scale(self) -> str:
        return f"{self.scale_milli // 1000}.{self.scale_milli % 1000:03d}"

    def evidence(self) -> dict[str, str | int]:
        return {
            "schema": "potbot.native-gguf-lora/1",
            "base_sha256": self.base_sha256,
            "adapter_sha256": self.sha256,
            "adapter_bytes": self.bytes,
            "scale_milli": self.scale_milli,
        }

    def verify_file(self, model_path: Path) -> None:
        try:
            if (
                not self.path.is_absolute()
                or self.path.resolve(strict=True) != self.path
                or self.path == model_path
                or self.path.suffix != ".gguf"
                or not self.path.is_file()
                or self.path.stat().st_size != self.bytes
                or self.path.samefile(model_path)
            ):
                raise StateMismatchError("Specialist adapter path or length differs from the pin")
            with self.path.open("rb") as f:
                if f.read(4) != b"GGUF":
                    raise StateMismatchError("Specialist adapter is not GGUF")
                f.seek(0)
                if hashlib.file_digest(f, "sha256").hexdigest() != self.sha256:
                    raise StateMismatchError("Specialist adapter hash differs from the pin")
        except OSError as exc:
            raise StateMismatchError("Specialist adapter file is unavailable") from exc
