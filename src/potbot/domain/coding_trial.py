"""Fixed coding comparison inputs. Only existing tools and prompt modes are eligible."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from potbot.domain.coding_actions import EXAMPLES
from potbot.domain.errors import InvalidInputError


@dataclass(frozen=True)
class Step:
    tools: tuple[str, ...]
    history: bool = True

    def packet(self, checks: list[str]) -> dict[str, Any]:
        if (
            type(self.history) is not bool
            or type(self.tools) is not tuple
            or not self.tools
            or len(set(self.tools)) != len(self.tools)
            or not set(self.tools) <= EXAMPLES.keys()
            or ("run_commands" in self.tools and "syntax" not in checks)
        ):
            raise InvalidInputError("Invalid coding comparison step")
        return dict(history=self.history, tools=list(self.tools))


@dataclass(frozen=True)
class Arm:
    model: str
    pin: str
    initial: Step
    followup: Step
    measure_process_memory: bool = False

    def packet(self, checks: list[str]) -> dict[str, Any]:
        if (
            type(self.measure_process_memory) is not bool
            or not self.model
            or self.model == "auto"
            or not re.fullmatch("[0-9a-f]{64}", self.pin)
        ):
            raise InvalidInputError("Exact coding deployment required")
        return dict(
            model=self.model,
            pin=self.pin,
            initial=self.initial.packet(checks),
            followup=self.followup.packet(checks),
            **({"measure_process_memory": True} if self.measure_process_memory else {}),
        )
