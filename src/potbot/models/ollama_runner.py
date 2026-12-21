"""Operator-owned loopback Ollama runner identity."""

from dataclasses import dataclass

from potbot.domain.errors import InvalidInputError


@dataclass(frozen=True, slots=True)
class LocalOllamaRunner:
    port: int = 11438
    device: str = "cpu"

    def __post_init__(self) -> None:
        if (
            type(self.port) is not int
            or not 1 <= self.port <= 65535
            or self.device not in ("cpu", "gpu")
        ):
            raise InvalidInputError(
                "A local Ollama runner needs a loopback port and cpu or gpu residency."
            )
        if self.port == 11438 and self.device != "cpu":
            raise InvalidInputError("Port 11438 is reserved for the dedicated CPU runner.")

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @classmethod
    def from_dict(cls, raw: object) -> "LocalOllamaRunner":
        if not isinstance(raw, dict) or set(raw) != {"port", "device"}:
            raise InvalidInputError("Ollama runner fields must be port and device.")
        return cls(raw["port"], raw["device"])

    def to_dict(self) -> dict[str, int | str]:
        return {"port": self.port, "device": self.device}


DEFAULT_OLLAMA_RUNNER = LocalOllamaRunner()
