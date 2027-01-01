"""Explicit, versioned model I/O contracts; no answer repair or hidden oracle.

Publisher format guidance and experiment-specific formatting are separated.
A model/adapter/decoding bundle must be qualified together before deployment.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.providers.protocols import parse_json

SCHEMA_TYPES = {"integer": int, "string": str, "boolean": bool}
PROFILE_GUIDANCE = {
    "semantic-record-v1": {
        "source": "Internal paired synthetic extraction experiment",
        "publisher": "No model-specific claim; native chat template remains the runner responsibility.",
        "experiment": "Put explicitly named typed fields in the system turn; preserve document and reject any extra or mistyped value.",
    },
    "qwen2-coder-native-v1": {
        "source": "https://huggingface.co/Qwen/Qwen2.5-Coder-0.5B-Instruct",
        "publisher": "Use the checkpoint chat template and decode only newly generated assistant tokens.",
        "experiment": "Concise task, explicit output shape; no arbitrary code execution.",
    },
    "lfm25-schema-v1": {
        "source": "https://huggingface.co/LiquidAI/LFM2.5-350M",
        "publisher": "Use the native chat template; structured-output and tool-use support; JSON tool calls may be requested in system instructions. Recommended sampling: temperature 0.1, top-k 50 and repetition penalty 1.05. Not recommended for knowledge-intensive programming.",
        "experiment": "Put exact JSON schema in system; normalize only an unambiguous completed answer. Decoding parameters must be recorded by the runner.",
    },
    "lfm-extract-schema-v1": {
        "source": "https://huggingface.co/LiquidAI/LFM2-1.2B-Extract",
        "publisher": "Supply a concrete schema and output format in the system prompt, document in the user turn, greedy decoding.",
        "experiment": "Evaluate document extraction separately from arithmetic and general reasoning.",
    },
    "minicheck-factual-v1": {
        "source": "https://huggingface.co/lytang/MiniCheck-RoBERTa-Large",
        "publisher": "Document/claim pair, supported/unsupported label.",
        "experiment": "Never add other models' opinions to the grounding document.",
    },
    "deberta-zero-shot-v1": {
        "source": "https://huggingface.co/MoritzLaurer/deberta-v3-base-zeroshot-v2.0-c",
        "publisher": "Zero-shot NLI classification using verbalized candidate labels and hypothesis templates.",
        "experiment": "Label ordering and positive class must be explicitly pinned.",
    },
    "bge-rerank-v1": {
        "source": "https://huggingface.co/BAAI/bge-reranker-v2-m3",
        "publisher": "Query/passage pairs; scalar relevance, optional sigmoid normalization.",
        "experiment": "Compare relevance, not factual support or free-text synthesis.",
    },
    "skywork-reward-v1": {
        "source": "https://huggingface.co/Skywork/Skywork-Reward-V2-Qwen3-0.6B",
        "publisher": "Score separate user/assistant conversations without a system prompt.",
        "experiment": "Compare preference scores; a winner is not independent answer verification.",
    },
    "qwen35-native-chat-v1": {
        "source": "https://huggingface.co/Qwen/Qwen3.5-35B-A3B",
        "publisher": "Use native chat template; explicitly select thinking or non-thinking mode and output format.",
        "experiment": "Require runner confirmation of requested thinking controls; never strip arbitrary reasoning.",
    },
    "gpt-oss-harmony-v1": {
        "source": "https://huggingface.co/openai/gpt-oss-20b",
        "publisher": "Use Harmony response format and explicit reasoning effort.",
        "experiment": "Require provider-native final-channel parsing, not regex recovery from reasoning.",
    },
    "gemini-native-chat-v1": {
        "source": "https://aistudio.google.com/docs/models/gemini-3.6-flash",
        "publisher": "Use the native Gemini chat endpoint with explicit output constraints.",
        "experiment": "Gemini 3.6 Flash can return a single JSON fence around a completed answer; normalize only the entire typed answer, preserving all semantic content. Qualify the exact model and profile jointly.",
    },
    "gemma4-native-chat-v1": {
        "source": "https://huggingface.co/google/gemma-4-E4B-it/blob/main/chat_template.jinja",
        "publisher": "Apply the canonical model chat template.",
        "experiment": "Treat template revision and reasoning control as part of deployment.",
    },
    "nemotron-native-chat-v1": {
        "source": "https://huggingface.co/nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-BF16",
        "publisher": "Native chat template, separate reasoning and nonreasoning controls, task-specific sampling.",
        "experiment": "Require verified final-channel parser; benchmark thinking controls separately.",
    },
    "phi4-reasoning-native-v1": {
        "source": "https://huggingface.co/microsoft/Phi-4-mini-reasoning",
        "publisher": "Use the model-native math reasoning chat format.",
        "experiment": "Do not infer final answer from a number inside reasoning.",
    },
    "granite4-native-chat-v1": {
        "source": "https://huggingface.co/ibm-granite/granite-4.0-micro",
        "publisher": "Use checkpoint's structured chat and explicit tool definitions.",
        "experiment": "Verify unsupported tools fail closed.",
    },
    "glm47-native-chat-v1": {
        "source": "https://huggingface.co/zai-org/GLM-4.7-Flash",
        "publisher": "Use native chat and compatible reasoning/tool parsers; preserved thinking for multi-turn agentic work.",
        "experiment": "Measure turn-level control and final output contract.",
    },
    "qwen3-coder-next-native-v1": {
        "source": "https://huggingface.co/Qwen/Qwen3-Coder-Next",
        "publisher": "Only non-thinking mode is supported; use native chat and tool templates.",
        "experiment": "Avoid imposing Qwen3.5 thinking controls.",
    },
    "deepseek-coder-v2-native-v1": {
        "source": "https://huggingface.co/deepseek-ai/DeepSeek-Coder-V2-Lite-Instruct",
        "publisher": "Apply checkpoint chat template for instruction tasks.",
        "experiment": "No implicit remote-code loading; require compatible installed runtime.",
    },
}
EXTRACTION_ADAPTERS = ("semantic-record-v1",)
TEXT_ADAPTERS = (
    "raw-v1",
    "qwen2-coder-native-v1",
    "lfm25-schema-v1",
    "lfm-extract-schema-v1",
    "qwen35-native-chat-v1",
    "gpt-oss-harmony-v1",
    "gemini-native-chat-v1",
    "gemma4-native-chat-v1",
    "nemotron-native-chat-v1",
    "phi4-reasoning-native-v1",
    "granite4-native-chat-v1",
    "glm47-native-chat-v1",
    "qwen3-coder-next-native-v1",
    "deepseek-coder-v2-native-v1",
)


@dataclass(frozen=True)
class AnswerContract:
    kind: Literal["integer", "object"]
    fields: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in {"integer", "object"}:
            raise InvalidInputError("Unknown answer contract")
        fields = tuple(tuple(f) for f in self.fields)
        object.__setattr__(self, "fields", fields)
        if self.kind == "integer" and fields or self.kind == "object" and not fields:
            raise InvalidInputError("Invalid contract shape")
        if (
            len(fields) > 64
            or len({k for k, _ in fields}) != len(fields)
            or any(
                not isinstance(k, str) or not 1 <= len(k) <= 128 or t not in SCHEMA_TYPES
                for k, t in fields
            )
        ):
            raise InvalidInputError("Invalid answer properties")

    @property
    def schema(self) -> dict[str, Any]:
        fields = self.fields if self.kind == "object" else (("answer", "integer"),)
        return {
            "type": "object",
            "properties": {k: {"type": t} for k, t in fields},
            "required": [k for k, _ in fields],
            "additionalProperties": False,
        }


@dataclass(frozen=True)
class AdaptedInput:
    profile: str
    system: str
    user: str
    output_contract: AnswerContract
    native_json: bool

    @property
    def digest(self) -> str:
        return content_hash(
            {
                "profile": self.profile,
                "system": self.system,
                "user": self.user,
                "schema": self.output_contract.schema,
                "native_json": self.native_json,
            }
        )


def compatible(profile: str, model: str) -> bool:
    name = model.casefold()
    return (
        profile in {"raw-v1", "semantic-record-v1"}
        or profile == "qwen2-coder-native-v1"
        and "qwen2.5-coder" in name
        or profile == "lfm25-schema-v1"
        and ("lfm2.5" in name or "lfm2-350m" in name)
        or profile == "lfm-extract-schema-v1"
        and "lfm2" in name
        and "extract" in name
        or profile == "qwen35-native-chat-v1"
        and ("qwen3.5" in name or "qwen3.6" in name)
        or profile == "gpt-oss-harmony-v1"
        and "gpt-oss" in name
        or profile == "gemini-native-chat-v1"
        and name == "gemini-3.6-flash"
        or profile == "gemma4-native-chat-v1"
        and ("gemma-4" in name or "gemma4" in name)
        or profile == "nemotron-native-chat-v1"
        and "nemotron" in name
        or profile == "phi4-reasoning-native-v1"
        and "phi-4" in name
        and "reasoning" in name
        or profile == "granite4-native-chat-v1"
        and ("granite-4" in name or "granite4" in name)
        or profile == "glm47-native-chat-v1"
        and ("glm-4.7" in name or "glm4.7" in name)
        or profile == "qwen3-coder-next-native-v1"
        and "qwen3-coder-next" in name
        or profile == "deepseek-coder-v2-native-v1"
        and "deepseek-coder-v2" in name
    )


def adapt_input(
    profile: str, model: str, system: str, task: str, contract: AnswerContract
) -> AdaptedInput:
    if profile not in TEXT_ADAPTERS + EXTRACTION_ADAPTERS or not compatible(profile, model):
        raise InvalidInputError("Adapter does not match exact requested model family")
    if (
        not isinstance(task, str)
        or not task.strip()
        or len(task.encode()) > 65536
        or not isinstance(system, str)
    ):
        raise InvalidInputError("Unbounded model input")
    if profile == "raw-v1":
        return AdaptedInput(profile, system, task, contract, False)
    if profile == "semantic-record-v1":
        if contract.kind != "object":
            raise InvalidInputError("Semantic record extraction requires named fields")
        # Types and field names only; never reference values or answer repair.
        fields = {key: typ for key, typ in contract.fields}
        msg = (
            system
            + "\nReturn data as a JSON object with the following schema:\n"
            + canonical_json(fields)
            + "\nOnly these fields. Use verified values."
        )
        return AdaptedInput(profile, msg, task, contract, False)
    if profile in {"lfm25-schema-v1", "lfm-extract-schema-v1"}:
        # Preserve the complete original task. Override only the transport
        # representation of numeric answers, not the requested semantics.
        msg = (
            system
            + "\nReturn data as a JSON object with this exact schema:\n"
            + canonical_json(contract.schema)
        )
        user = (
            task
            + "\nRespond with the JSON schema from the system message. Do not duplicate the input or add explanations."
        )
        return AdaptedInput(profile, msg, user, contract, True)
    output = (
        "Return only the decimal integer."
        if contract.kind == "integer"
        else "Return one JSON object matching this exact schema: " + canonical_json(contract.schema)
    )
    return AdaptedInput(profile, system, task + "\n" + output, contract, False)


_FENCE = re.compile(r"\A\x60\x60\x60(?:json|text)?[ \t]*\r?\n(.*?)\r?\n\x60\x60\x60\Z", re.I | re.S)
_INT = re.compile(r"\A[+-]?(?:0|[1-9][0-9]{0,8})(?:\.0+)?\Z")


def _integer(value: Any) -> int:
    if type(value) is int and abs(value) <= 999999999:
        return value
    if (
        type(value) is float
        and math.isfinite(value)
        and value.is_integer()
        and abs(value) <= 999999999
    ):
        return int(value)
    if isinstance(value, str) and _INT.fullmatch(value):
        # A complete integral decimal is an equivalent representation.
        return int(value.split(".")[0])
    raise InvalidInputError("Output is not an unambiguous integer")


def adapt_output(
    profile: str, raw: str, contract: AnswerContract, *, finish_reason: str | None
) -> str | None:
    if (
        profile not in TEXT_ADAPTERS + EXTRACTION_ADAPTERS
        or finish_reason != "stop"
        or not isinstance(raw, str)
        or len(raw.encode()) > 32768
    ):
        return None
    if profile == "raw-v1":
        return raw
    if profile == "semantic-record-v1":
        if contract.kind != "object":
            return None
        try:
            data = parse_json(raw)
            if not isinstance(data, dict) or set(data) != {k for k, _ in contract.fields}:
                return None
            if any(type(data[k]) is not SCHEMA_TYPES[t] for k, t in contract.fields):
                return None
            return canonical_json(data)
        except Exception:
            return None
    text = raw.strip()
    match = _FENCE.fullmatch(text)
    if match:
        text = match.group(1).strip()
    try:
        if contract.kind == "integer":
            if _INT.fullmatch(text):
                return str(_integer(text))
            data = parse_json(text)
            if not isinstance(data, dict) or set(data) != {"answer"}:
                return None
            return str(_integer(data["answer"]))
        data = parse_json(text)
        if not isinstance(data, dict) or set(data) != {k for k, _ in contract.fields}:
            return None
        normalized: dict[str, object] = {}
        for k, typ in contract.fields:
            val = data[k]
            if typ == "integer":
                normalized[k] = _integer(val)
            elif type(val) is SCHEMA_TYPES[typ]:
                normalized[k] = val
            else:
                return None
        return canonical_json(normalized)
    except Exception:
        # No extraction of numbers from prose, no answering for the model.
        return None


def native_inputs(profile: str, *, task: str, items: tuple[str, ...]) -> tuple[Any, ...]:
    if (
        not isinstance(task, str)
        or not task
        or not items
        or any(not isinstance(x, str) or not x for x in items)
    ):
        raise InvalidInputError("Native adapter needs bounded text records")
    if profile in {"minicheck-factual-v1", "bge-rerank-v1"}:
        return tuple((task, item) for item in items)
    if profile == "deberta-zero-shot-v1":
        return tuple((task, "This example is about " + item + ".") for item in items)
    if profile == "skywork-reward-v1":
        return tuple(
            [{"role": "user", "content": task}, {"role": "assistant", "content": item}]
            for item in items
        )
    raise InvalidInputError("Unknown native scoring profile")


def unique_score_winner(scores: Sequence[float]) -> int | None:
    if not scores or any(type(s) not in (float, int) or not math.isfinite(s) for s in scores):
        raise InvalidInputError("Native scores must be finite")
    greatest = max(scores)
    matches = [i for i, s in enumerate(scores) if s == greatest]
    return matches[0] if len(matches) == 1 else None


def contract_from_shape(shape: dict[str, Any] | None) -> AnswerContract:
    """Make a schema from names/types only, not the task's reference values."""
    if shape is None:
        return AnswerContract("integer")
    types = {v: k for k, v in SCHEMA_TYPES.items()}
    try:
        return AnswerContract(
            "object", tuple((k, types[type(v)]) for k, v in sorted(shape.items()))
        )
    except KeyError as exc:
        raise InvalidInputError("Unsupported probe shape") from exc


def graph_profile_supported(profile: str, role: str) -> bool:
    return (
        profile in TEXT_ADAPTERS
        and role
        in {"hypothesis_generator", "critic", "investigator", "steering_evaluator", "synthesizer"}
        and not (profile == "lfm-extract-schema-v1" and role == "synthesizer")
    )


def _graph_schema(role: str, context: dict[str, Any]) -> dict[str, Any] | None:
    from potbot.models.reasoning_schema import ReasoningOutputSpec

    if role == "synthesizer":
        return None
    if role == "hypothesis_generator":
        return ReasoningOutputSpec(role).schema()
    if role == "critic":
        return ReasoningOutputSpec(
            role, tuple(row["node_id"] for row in context["branches"])
        ).schema()
    if role == "investigator":
        fields = {"queries": {"type": "array", "items": {"type": "string"}, "maxItems": 3}}
    elif role == "steering_evaluator":
        fields = {
            "decision": {
                "type": "string",
                "enum": ["spawn_hypothesis", "reopen_branch", "no_change", "needs_clarification"],
            },
            "explanation": {"type": "string"},
            "branch_id": {"type": ["string", "null"]},
            "hypothesis": {"type": ["string", "null"]},
        }
    else:
        raise InvalidInputError("Unknown graph answer contract")
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def adapt_graph_input(
    profile: str, model: str, system: str, task: str, role: str, context: dict[str, Any]
) -> tuple[str, str]:
    """Preserve all original constraints; specialize only the wire representation."""
    if not compatible(profile, model) or not graph_profile_supported(profile, role):
        raise InvalidInputError("Unsupported exact graph I/O profile")
    if profile == "raw-v1":
        return system, task
    schema = _graph_schema(role, context)
    if schema is None:
        return (
            system,
            task + "\nReturn only the final user-facing answer, without a copy of the task.",
        )
    if profile in {"lfm25-schema-v1", "lfm-extract-schema-v1"}:
        return (
            system
            + "\nReturn one JSON object matching this exact schema:\n"
            + canonical_json(schema),
            task + "\nReturn only that JSON object, not the schema or the input packet.",
        )
    return (
        system,
        task + "\nReturn exactly the JSON object specified by the original system instructions.",
    )


def adapt_graph_output(profile: str, role: str, raw: str, *, finish_reason: str) -> str | None:
    """Only canonicalize a complete literal object; existing role validator remains authoritative."""
    if (
        not graph_profile_supported(profile, role)
        or finish_reason != "stop"
        or not isinstance(raw, str)
        or len(raw.encode()) > 32768
    ):
        return None
    if profile == "raw-v1" or role == "synthesizer":
        return raw
    from potbot.models.native_results import strict_object

    text = raw.strip()
    match = _FENCE.fullmatch(text)
    if match:
        text = match.group(1).strip()
    try:
        return canonical_json(strict_object(text, maximum=32768))
    except InvalidInputError:
        return None
