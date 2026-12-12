"""Strict native coding streams. No tool proposal escapes before terminal evidence."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from potbot.domain.coding_actions import admit
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.model_proposals import ControllerIdentity
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.providers.client import _sse
from potbot.models.providers.contracts import ProviderAPIError, ProviderSelection, ProviderUsage
from potbot.models.providers.protocols import parse_json, usage_from

Row = dict[str, Any]
MAX_STREAM = 131072


def require(ok: object) -> None:
    if not ok:
        raise ProviderAPIError("invalid_native_call_stream", dispatched=True)


def name(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isprintable()
        or not 1 <= len(value) <= 256
    ):
        raise ProviderAPIError("invalid_native_identity", dispatched=True)
    return value


def index(i: Any) -> int:
    if type(i) is not int or not 0 <= i < 4:
        raise ProviderAPIError("invalid_native_index", dispatched=True)
    return i


def chat(events: Iterator[Row], model: str) -> tuple[list[Row], Row]:
    calls: dict[int, Row] = {}
    finished = False
    usage = None
    identity = None
    for e in events:
        if e.get("done") is True:
            if not finished or not isinstance(usage, dict):
                raise ValueError
            return [calls[i] for i in range(len(calls))], usage
        require(e["model"] == model and name(e["id"]) == (identity or e["id"]))
        identity = e["id"]
        if e.get("usage") is not None:
            require(usage is None)
            usage = e["usage"]
        if not e["choices"]:
            if not finished or not isinstance(usage, dict):
                raise ValueError
            continue
        require(not finished and len(e["choices"]) == 1)
        choice = e["choices"][0]
        require(index(choice["index"]) == 0)
        d = choice["delta"]
        require(not d.get("content") and not d.get("refusal") and not d.get("function_call"))
        for piece in d.get("tool_calls", []):
            i = index(piece["index"])
            fn = piece["function"]
            if i not in calls:
                require(piece["type"] == "function")
                calls[i] = {"id": name(piece["id"]), "name": name(fn["name"]), "arguments": ""}
            else:
                require(
                    piece.get("id") is None
                    and fn.get("name") is None
                    and piece.get("type", "function") == "function"
                )
            calls[i]["arguments"] += fn.get("arguments", "")
        if choice.get("finish_reason") is not None:
            require(choice["finish_reason"] == "tool_calls")
            finished = True
        require(usage is None or finished)
    raise ValueError


def responses(events: Iterator[Row], model: str) -> tuple[list[Row], Row]:
    calls: list[Row] = []
    closed: set[int] = set()
    completed: set[int] = set()
    response_id = None
    for e in events:
        kind = e["type"]
        if kind in {"response.created", "response.in_progress", "response.completed"}:
            response = e["response"]
            require(
                response["model"] == model
                and name(response["id"]) == (response_id or response["id"])
            )
            response_id = response["id"]
            if kind != "response.completed":
                require(response["status"] == "in_progress")
                continue
            require(
                response["status"] == "completed"
                and not response.get("error")
                and len(completed) == len(calls) == len(response["output"])
            )
            for item, call in zip(response["output"], calls, strict=True):
                require(all(item[k] == call[k] for k in call) and item["status"] == "completed")
            return [
                dict(id=c["call_id"], name=c["name"], arguments=c["arguments"]) for c in calls
            ], response["usage"]
        require(response_id and e.get("response_id", response_id) == response_id)
        i = index(e["output_index"])
        if kind == "response.output_item.added":
            item = e["item"]
            require(i == len(calls) and item["type"] == "function_call" and item["arguments"] == "")
            require(all(c["id"] != item["id"] for c in calls))
            calls.append(
                dict(
                    type="function_call",
                    id=name(item["id"]),
                    call_id=name(item["call_id"]),
                    name=name(item["name"]),
                    arguments="",
                )
            )
            continue
        call = calls[i]
        require(i not in completed)
        if kind == "response.output_item.done":
            require(
                i in closed
                and all(e["item"][k] == call[k] for k in call)
                and e["item"]["status"] == "completed"
            )
            completed.add(i)
            continue
        require(i not in closed and e["item_id"] == call["id"])
        if kind == "response.function_call_arguments.delta":
            call["arguments"] += e["delta"]
        else:
            require(
                kind == "response.function_call_arguments.done"
                and e["arguments"] == call["arguments"]
                and e.get("name", call["name"]) == call["name"]
            )
            closed.add(i)
    raise ValueError


def messages(events: Iterator[Row], model: str) -> tuple[list[Row], Row]:
    calls: list[Row] = []
    usage: Row = {}
    active = False
    finished = False
    started = False
    for e in events:
        kind = e["type"]
        if kind == "ping":
            continue
        if not started:
            require(
                kind == "message_start"
                and e["message"]["model"] == model
                and not e["message"].get("content")
            )
            usage.update(e["message"]["usage"])
            started = True
        elif kind == "message_stop":
            require(finished)
            return calls, usage
        elif kind == "message_delta":
            require(
                not active
                and not finished
                and e["delta"]["stop_reason"] == "tool_use"
                and "output_tokens" in e["usage"]
            )
            require(
                "input_tokens" not in e["usage"]
                or usage.get("input_tokens") == e["usage"]["input_tokens"]
            )
            usage.update(e["usage"])
            finished = True
        elif kind == "content_block_start":
            block = e["content_block"]
            require(
                not active
                and not finished
                and index(e["index"]) == len(calls)
                and block["type"] == "tool_use"
                and block["input"] == {}
            )
            calls.append(dict(id=name(block["id"]), name=name(block["name"]), arguments=""))
            active = True
        else:
            require(active and index(e["index"]) == len(calls) - 1)
            if kind == "content_block_stop":
                calls[-1]["arguments"] = calls[-1]["arguments"] or "{}"
                active = False
            else:
                require(kind == "content_block_delta" and e["delta"]["type"] == "input_json_delta")
                calls[-1]["arguments"] += e["delta"]["partial_json"]
    raise ValueError


def gemini(events: Iterator[Row], model: str) -> tuple[list[Row], Row]:
    calls: list[Row] = []
    identity = None
    for e in events:
        require(
            e["modelVersion"] == model
            and not e.get("promptFeedback", {}).get("blockReason")
            and len(e["candidates"]) == 1
            and name(e["responseId"]) == (identity or e["responseId"])
        )
        identity = e["responseId"]
        candidate = e["candidates"][0]
        require(index(candidate.get("index", 0)) == 0)
        for part in candidate.get("content", {}).get("parts", []):
            require(not set(part) - {"functionCall", "thoughtSignature"} and len(calls) < 4)
            fn = part["functionCall"]
            require(not set(fn) - {"name", "id", "args"})
            call = dict(
                id=name(fn["id"]), name=name(fn["name"]), arguments=canonical_json(fn["args"])
            )
            if "thoughtSignature" in part:
                signature = part["thoughtSignature"]
                require(
                    isinstance(signature, str)
                    and signature.isascii()
                    and 0 < len(signature) <= 8192
                )
                call["signature"] = signature
            calls.append(call)
        if candidate.get("finishReason"):
            require(candidate["finishReason"] == "STOP")
            return calls, e["usageMetadata"]
    raise ValueError


def decode(
    selection: ProviderSelection,
    chunks: Iterator[bytes],
    identity: ControllerIdentity,
    allowed: tuple[str, ...],
) -> tuple[list[Row], ProviderUsage]:
    protocol = selection.protocol
    readers = {
        "responses": responses,
        "chat_completions": chat,
        "messages": messages,
        "gemini": gemini,
    }
    if not protocol or protocol not in readers:
        raise ProviderAPIError("unsupported_native_protocol", dispatched=False)

    def documents() -> Iterator[Row]:
        for n, (event, data) in enumerate(_sse(chunks, MAX_STREAM)):
            require(n < 2048)
            if protocol == "chat_completions" and data == "[DONE]":
                yield {"done": True}
                continue
            row = parse_json(data)
            require(
                "done" not in row
                and not row.get("error")
                and (not event or event == "message" or event == row.get("type"))
            )
            yield row

    try:
        events = documents()
        rows, counts = readers[protocol](events, selection.model)
        require(next(events, None) is None)
        usage = usage_from(protocol, counts)
        if not usage or not usage.input_tokens or not usage.output_tokens:
            raise ValueError
        require(1 <= len(rows) <= 4 and len({r["id"] for r in rows}) == len(rows))
        actions = []
        for row in rows:
            args = parse_json(row.pop("arguments"))
            require(not {"id", "tool"} & args.keys())
            row["args"] = args
            row["local"] = "n_" + content_hash([identity.to_dict(), row["id"]])[:32]
            actions.append(dict(args, id=row["local"], tool=row["name"]))
        admit({"actions": actions}, identity, allowed)
        return rows, usage
    except (
        ScopeDeniedError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        UnicodeError,
        RecursionError,
    ):
        raise ProviderAPIError("invalid_native_call_stream", dispatched=True) from None
