"""Use compact, typed workflow packets with the small installed Qwen models."""

from __future__ import annotations

import json
from typing import Final

from potbot.domain.serialization import canonical_json
from potbot.models.prompt_compiler import REASONING_PACKET_PREFIX

QWEN_WORKFLOW_VARIANT: Final = "qwen_workflow_v1"
SMALL_QWEN_MODELS = frozenset({"qwen2.5-coder:1.5b", "qwen3.5:0.8b", "qwen3.5:2b"})
_FIELDS = {"task", "constraints", "evidence", "context"}


def compact_qwen_packet(model: str, prompt: str) -> str:
    """Separate one task from its data, preserving all facts and constraints."""
    if model not in SMALL_QWEN_MODELS or not prompt.startswith(REASONING_PACKET_PREFIX):
        return prompt
    try:
        packet = json.loads(prompt.removeprefix(REASONING_PACKET_PREFIX))
        if (
            not isinstance(packet, dict)
            or packet.keys() != _FIELDS
            or not isinstance(packet["task"], str)
            or not isinstance(packet["constraints"], list)
            or not isinstance(packet["evidence"], list)
            or not isinstance(packet["context"], dict)
        ):
            return prompt
        # Accept the reasoning compiler's exact serialization. Other callers
        # can choose their own prompt layout, even with a similar heading.
        if prompt != REASONING_PACKET_PREFIX + json.dumps(
            packet, sort_keys=True, ensure_ascii=False, allow_nan=False
        ):
            return prompt
        task = canonical_json(packet["task"])
        data = canonical_json(
            {name: packet[name] for name in ("constraints", "evidence", "context")}
        )
    except (ValueError, TypeError, RecursionError):
        return prompt
    return f"Task (JSON string)\n{task}\nInput data (JSON)\n{data}"
