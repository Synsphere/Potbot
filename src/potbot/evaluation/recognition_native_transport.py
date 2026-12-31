"""Scoped native receipt verification for the observed Qwen2B CPU envelope.

This is a benchmark-only parser for the pinned four-choice recognition
profile, not a generic response normalizer, runtime admission, or semantic
grader. Callers must independently establish actual owner-bound receipts,
the frozen plan/content hashes and native full/body decode observations.
The immutable API response is never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from typing import Any

from potbot.domain.serialization import canonical_json

SCOPE = "bytefables-qwen2b-cpu-exact-empty-chat-envelope/1"
PROFILE_SHA256 = "50e0d0da6baae4b8783c62392b21d4a0a08381065ac37f9ed9f258f995b9a848"
TRANSPORT_HELPER_SHA256 = "6607a06239753d2570b2dfa722ca9ddaf7814bf750ac7233f29a4ad2ef6e1477"
BINARY_SHA256 = "7398415776427543d9c123a8473f20890f310d72cf6cc7500cf54266c6558ff6"
MODEL = "qwen3.5:2b"
SYSTEM = (
    "You are a paraphrase recognition classifier. Follow the user instruction exactly "
    "and return only the requested JSON object."
)
LABELS = ("A", "B", "C", "D")
CHOICES = tuple(canonical_json({"choice": label}) for label in LABELS)
GRAMMAR = "root ::= " + " | ".join(json.dumps(v, ensure_ascii=False) for v in CHOICES) + "\n"
WRAPPER = "<think>\n\n</think>\n\n"
GENERATION_PROMPT = "<|im_start|>assistant\n" + WRAPPER
EOS_ID = 248046
EOS_PIECE = "<|im_end|>"
EOG = {
    248044: "<|endoftext|>",
    EOS_ID: EOS_PIECE,
    248063: "<|fim_pad|>",
    248064: "<|repo_name|>",
    248065: "<|file_sep|>",
}


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest(value: object) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _object(text: object, *, limit: int = 262144) -> dict[str, Any]:
    if type(text) is not str or not 0 < len(text.encode("utf-8")) <= limit:
        raise ValueError("Bounded JSON object required")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            _require(key not in result, "Duplicate JSON field")
            result[key] = value
        return result

    def nonfinite(_: str) -> None:
        raise ValueError("Nonfinite JSON")

    value = json.loads(text, object_pairs_hook=pairs, parse_constant=nonfinite)
    if type(value) is not dict:
        raise ValueError("Expected JSON object")
    return dict(value)


def _ids(value: object) -> bool:
    return type(value) is list and all(type(x) is int and 0 <= x < 2**31 for x in value)


def _time(value: Any) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _require(stamp.tzinfo is not None, "Receipt time must be aware")
    return stamp


def _startup_trace(trace: str) -> dict[str, Any]:
    _require(
        type(trace) is str and 0 < len(trace.encode("utf-8")) <= 131072,
        "Bounded native startup trace required",
    )
    eos = re.findall(r"print_info: EOS token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    eog = re.findall(r"print_info: EOG token\s*=\s*(\d+) '([^'\r\n]+)'\s*$", trace, re.M)
    metadata = re.findall(r"tokenizer\.ggml\.eos_token_id u32\s*=\s*(\d+)\s*$", trace, re.M)
    _require(
        eos == [(str(EOS_ID), EOS_PIECE)]
        and metadata == [str(EOS_ID)]
        and sorted(eog) == sorted((str(k), v) for k, v in EOG.items()),
        "Exact startup EOS/EOG evidence differs",
    )
    return {
        "eos_id": EOS_ID,
        "eos_piece": EOS_PIECE,
        "eog": {str(k): v for k, v in EOG.items()},
        "trace_sha256": _sha(trace),
    }


def verify_exact_recognition_receipts(
    *,
    profile_sha256: str,
    plan_sha256: str,
    row: dict[str, Any],
    owner_ready: dict[str, Any],
    intent: dict[str, Any],
    raw_return: dict[str, Any],
    terminal: dict[str, Any],
) -> str:
    """Return the canonical native body after receipt and full/body decode proof.

    The exact profile is the fresh, separately measured CPU DEV transport only.
    Callers supply independently verified owner/plan/actual observations. A
    valid return here is not proof of host custody, semantic equivalence, or
    production quality. There is no stripping, repair, retry, or fallback.
    """
    _require(
        profile_sha256 == PROFILE_SHA256 and _digest(plan_sha256),
        "Only the exact recognition benchmark profile is supported",
    )
    _require(
        set(row) == {"case_id", "index", "wire", "wire_sha256"}
        and type(row["index"]) is int
        and 0 <= row["index"] < 12
        and _digest(row["case_id"])
        and _digest(row["wire_sha256"])
        and row["wire_sha256"] == _sha(row["wire"]),
        "Exact frozen recognition row required",
    )
    wire = _object(row["wire"])
    messages = wire.get("messages")
    _require(
        canonical_json(wire) == row["wire"]
        and type(messages) is list
        and len(messages) == 2
        and messages[0] == {"role": "system", "content": SYSTEM}
        and type(messages[1]) is dict
        and set(messages[1]) == {"role", "content"}
        and messages[1]["role"] == "user"
        and type(messages[1]["content"]) is str,
        "Exact recognition prompt structure required",
    )
    expected = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0,
        "seed": 839,
        "max_tokens": 128,
        "stream": False,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "grammar": GRAMMAR,
        "grammar_lazy": False,
        "backend_sampling": False,
        "verbose": True,
        "reasoning_format": "none",
        "return_tokens": True,
    }
    _require(canonical_json(wire) == canonical_json(expected), "Exact recognition wire differs")
    prompt = (
        f"<|im_start|>system\n{SYSTEM}<|im_end|>\n<|im_start|>user\n"
        f"{messages[1]['content']}<|im_end|>\n" + GENERATION_PROMPT
    )
    _require(
        [e.get("phase") for e in (owner_ready, intent, raw_return, terminal)]
        == ["owner-ready", "intent", "raw-return", "terminal"],
        "Matched native receipt phases required",
    )
    owner = owner_ready.get("owner")
    _require(
        type(owner) is dict
        and set(owner) == {"binary_sha256", "birth", "pid"}
        and owner["binary_sha256"] == BINARY_SHA256
        and type(owner["pid"]) is int
        and owner["pid"] > 0
        and type(owner["birth"]) in (int, float)
        and math.isfinite(owner["birth"])
        and owner["birth"] > 0
        and canonical_json(owner)
        == canonical_json(intent.get("owner"))
        == canonical_json(terminal.get("owner")),
        "Exact observed owner binding differs",
    )
    _require(
        owner_ready.get("startup_tokenizer_eog_proof")
        == _startup_trace(owner_ready["startup_tokenizer_trace"]),
        "Actual startup proof differs",
    )
    iid = intent.get("intent_id")
    _require(
        type(iid) is str
        and re.fullmatch(r"[a-f0-9]{32}", iid) is not None
        and all(
            e.get("intent_id") == iid and type(e.get("index")) is int and e["index"] == row["index"]
            for e in (intent, raw_return, terminal)
        )
        and all(
            e.get("case_id") == row["case_id"] and e.get("wire_sha256") == row["wire_sha256"]
            for e in (intent, terminal)
        )
        and intent.get("plan_sha256") == plan_sha256
        and all(
            _time(x["time"]) <= _time(y["time"])
            for x, y in zip(
                (owner_ready, intent, raw_return), (intent, raw_return, terminal), strict=True
            )
        ),
        "Native intent/plan/receipt binding differs",
    )
    prompt_ids = intent.get("prompt_token_ids")
    _require(
        _ids(prompt_ids)
        and 0 < len(prompt_ids) <= 2048 - 128
        and intent.get("prompt_sha256") == terminal.get("actual_prompt_sha256") == _sha(prompt),
        "Native prompt token commitment differs",
    )
    raw = raw_return.get("raw")
    _require(
        type(raw) is str
        and type(raw_return.get("status")) is int
        and raw_return["status"] == 200
        and _sha(raw) == raw_return.get("raw_sha256") == terminal.get("raw_sha256"),
        "Raw native response identity differs",
    )
    reply = _object(raw)
    choices = reply.get("choices")
    _require(
        reply.get("model") == MODEL
        and type(choices) is list
        and len(choices) == 1
        and type(choices[0]) is dict,
        "Exact native model and choice required",
    )
    choice = choices[0]
    message = choice.get("message")
    verbose = reply.get("__verbose")
    _require(
        type(choice.get("index")) is int
        and choice["index"] == 0
        and choice.get("finish_reason") == "stop"
        and type(message) is dict
        and set(message) == {"role", "content"}
        and message["role"] == "assistant"
        and type(verbose) is dict
        and type(verbose.get("content")) is str,
        "Native choice or verbose result differs",
    )
    body = verbose["content"]
    _require(
        message["content"] == WRAPPER + body
        and body in CHOICES
        and _object(body)["choice"] in LABELS,
        "Only an exact empty API envelope plus canonical native choice is supported",
    )
    settings = verbose.get("generation_settings")
    _require(
        type(settings) is dict
        and settings.get("grammar") == terminal.get("actual_grammar") == GRAMMAR
        and settings.get("grammar_lazy") is False
        and settings.get("backend_sampling") is False
        and type(settings.get("seed")) is int
        and settings["seed"] == 839
        and type(settings.get("temperature")) in (int, float)
        and settings["temperature"] == 0
        and settings.get("generation_prompt") == GENERATION_PROMPT
        and verbose.get("prompt") == prompt
        and verbose.get("stop_type") == "eos"
        and verbose.get("stop") is True
        and verbose.get("stopping_word") == ""
        and verbose.get("truncated") is False,
        "Actual grammar, sampler, prompt or EOS proof differs",
    )
    ids = verbose.get("tokens")
    usage = reply.get("usage")
    _require(
        _ids(ids)
        and 2 <= len(ids) <= 128
        and ids[-1] == EOS_ID
        and all(x not in EOG for x in ids[:-1])
        and canonical_json(ids) == canonical_json(terminal.get("actual_native_token_ids"))
        and type(usage) is dict
        and all(
            type(usage.get(k)) is int
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        and type(verbose.get("tokens_predicted")) is int
        and verbose["tokens_predicted"] == usage["completion_tokens"] == len(ids)
        and usage["prompt_tokens"] == len(prompt_ids)
        and usage["total_tokens"] == len(prompt_ids) + len(ids)
        and canonical_json(usage) == canonical_json(terminal.get("usage")),
        "Native EOS and token accounting differs",
    )
    for field, wanted_ids, content in (
        ("full_decode", ids, body + EOS_PIECE),
        ("body_decode", ids[:-1], body),
    ):
        obs = terminal.get(field)
        _require(
            type(obs) is dict
            and set(obs) == {"request_token_ids", "raw_response_json"}
            and canonical_json(obs["request_token_ids"]) == canonical_json(wanted_ids)
            and _object(obs["raw_response_json"]) == {"content": content},
            "Exact native full/body decode evidence differs",
        )
    _require(
        terminal.get("answer") == body
        and terminal.get("transport_helper_sha256") == TRANSPORT_HELPER_SHA256,
        "Verified terminal body or transport identity differs",
    )
    return body
