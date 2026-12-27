"""Immutable operator-owned native Ollama generation settings.

The exact profile participates in the local routing evidence identity.
It does not grant model use, device allocation or tool authority.
"""

from dataclasses import dataclass
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError


@dataclass(frozen=True, slots=True)
class LocalGenerationProfile:
    context_tokens: int
    cpu_threads: int
    gpu_layers: int | None
    think: bool | Literal["low", "medium", "high"]
    seed: int
    qualification_output_tokens: int
    qualification_timeout_seconds: int
    qualification_adapter: str | None = None
    minimum_vram_fraction: float | None = None

    def __post_init__(self) -> None:
        fields = (
            (self.context_tokens, 1024, 32768),
            (self.cpu_threads, 1, 32),
            (self.seed, 0, 2**31 - 1),
            (self.qualification_output_tokens, 48, 4096),
            (self.qualification_timeout_seconds, 60, 300),
        )
        if (
            any(type(v) is not int or not lo <= v <= hi for v, lo, hi in fields)
            or (
                type(self.think) is not bool
                and (
                    type(self.think) is not str
                    or self.think not in ("low", "medium", "high")
                    or self.qualification_adapter != "gpt-oss-harmony-v1"
                )
            )
            or self.qualification_adapter
            not in (
                None,
                "raw-v1",
                "gemma4-native-chat-v1",
                "qwen35-native-chat-v1",
                "nemotron-native-chat-v1",
                "gpt-oss-harmony-v1",
            )
            or (
                self.gpu_layers is not None
                and (type(self.gpu_layers) is not int or not 1 <= self.gpu_layers <= 256)
            )
            or (
                self.minimum_vram_fraction is not None
                and (
                    type(self.minimum_vram_fraction) not in (int, float)
                    or not 0 < self.minimum_vram_fraction <= 1
                )
            )
            or self.qualification_output_tokens + 512 >= self.context_tokens
        ):
            raise InvalidInputError("Invalid pinned Ollama generation profile.")

    @classmethod
    def from_dict(cls, raw: object) -> "LocalGenerationProfile":
        optional = {"qualification_adapter", "minimum_vram_fraction"}
        if not isinstance(raw, dict) or not set(cls.__dataclass_fields__) - optional <= set(
            raw
        ) <= set(cls.__dataclass_fields__):
            raise InvalidInputError("An Ollama generation profile needs all exact fields.")
        return cls(**raw)

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}
