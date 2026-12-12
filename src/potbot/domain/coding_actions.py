"""Provider-independent, bounded coding actions. Models never supply an argv, root or grant."""

from __future__ import annotations

import base64
import difflib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from potbot.domain.errors import InvalidInputError, OperationTimeoutError, ScopeDeniedError
from potbot.domain.execution import ActionProposal, ToolDefinition, ToolRegistry
from potbot.domain.model_proposals import (
    ControllerIdentity,
    ModelActionFrame,
    ModelActionProposal,
    ProposalAuthority,
    admit_action_frame,
)
from potbot.domain.serialization import canonical_json, content_hash
from potbot.tools.repository_snapshot import RepositorySnapshot

PROFILE = "home-coding-v1"
MAX_TURNS = 6
READS: dict[str, dict[str, Any]] = {
    "repo_state": {},
    "list_files": {"offset": 0},
    "read_files": {"paths": ["main.py"], "start": 1, "count": 40},
    "search_codebase": {"query": "return", "regex": False, "offset": 0},
    "find_symbol": {"name": "calculate", "offset": 0},
    "watch_job": {},
    "lookup_evidence": {"index": 0},
}
EXAMPLES: dict[str, dict[str, Any]] = {
    **READS,
    "apply_patch": {"path": "main.py", "old": "exact old text", "new": "replacement"},
    "run_checks": {},
    "run_commands": {"command": "syntax"},
    "ask_question": {"question": "Which rounding rule should apply?"},
    "complete": {},
}
REGISTRY = ToolRegistry(
    tuple(
        ToolDefinition(
            name,
            "coding." + name,
            ("workspace", PROFILE, name),
            mutates=name == "apply_patch",
            allow_arguments=True,
            timeout_ms=60000 if name in {"run_checks", "run_commands", "apply_patch"} else 5000,
            max_output_bytes=16384,
        )
        for name in EXAMPLES
    )
)
TOOLS_SHA = content_hash(
    {k: {"example": v, "definition": REGISTRY.get(k).fingerprint} for k, v in EXAMPLES.items()}
)


def text_files(snapshot: RepositorySnapshot) -> dict[str, str]:
    result = {}
    for entry in json.loads(snapshot.payload)["files"]:
        name = entry["path"]
        if (
            PurePosixPath(name).suffix.lower() not in {".py", ".md", ".rst", ".toml", ".txt"}
            or entry["size"] > 65536
        ):
            continue
        try:
            text = base64.b64decode(entry["data"]).decode()
        except UnicodeError:
            continue
        if "\0" not in text:
            result[name] = text
    return result


def editable(files: dict[str, str]) -> list[str]:
    return sorted(
        path
        for path in files
        if path.endswith(".py")
        and not any("test" in p.lower() for p in path.split("/"))
        and PurePosixPath(path).name
        not in {"conftest.py", "sitecustomize.py", "usercustomize.py", "setup.py"}
    )


def replace_text(
    files: dict[str, str], changes: dict[str, str], args: dict[str, Any]
) -> tuple[dict[str, str], str]:
    name = args["path"]
    if name not in editable(files):
        raise ScopeDeniedError("Only listed Python source files may change")
    current = changes.get(name, files[name])
    old, new = args["old"], args["new"]
    if "\r\n" in current and "\r" not in old + new:
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    if not old or current.count(old) != 1 or new == old:
        raise InvalidInputError("Read the exact current file and replace one unique substring")
    updated = current.replace(old, new, 1)
    if not files[name].endswith("\n") or not updated.endswith("\n"):
        raise InvalidInputError("This patch profile requires final newlines")
    candidate = {**changes, name: updated}
    candidate = {k: v for k, v in candidate.items() if files[k] != v}
    diff = "".join(
        line
        for k in sorted(candidate)
        for line in difflib.unified_diff(
            files[k].splitlines(True), candidate[k].splitlines(True), "a/" + k, "b/" + k
        )
    )
    if not diff or len(diff.encode()) > 32768:
        raise InvalidInputError("Supply a nonempty patch under 32 KiB")
    return candidate, diff


@dataclass(frozen=True)
class Call:
    id: str
    tool: str
    args: dict[str, Any]


def admit(value: object, identity: ControllerIdentity, allowed: tuple[str, ...]) -> list[Call]:
    items = value["actions"] if isinstance(value, dict) and set(value) == {"actions"} else [value]
    if not isinstance(items, list) or not 1 <= len(items) <= 4:
        raise InvalidInputError("Return one action or up to four independent reads")
    calls = []
    proposals = []
    for i, item in enumerate(items):
        if (
            not isinstance(item, dict)
            or not isinstance(tool := item.get("tool"), str)
            or tool not in allowed
            or tool not in EXAMPLES
        ):
            raise InvalidInputError("Choose a tool in the supplied inventory")
        if len(items) > 1 and tool not in READS:
            raise InvalidInputError("Mutations and checks must be requested individually")
        args = {k: v for k, v in item.items() if k not in {"id", "tool"}}
        example = EXAMPLES[tool]
        if args.keys() - example.keys():
            raise InvalidInputError("Unexpected tool arguments")
        for k, v in example.items():
            if k in {"offset", "start", "count", "regex"}:
                args.setdefault(k, v)
            if type(args.get(k)) is not type(v):
                raise InvalidInputError("Missing or mistyped tool argument")
        if any(isinstance(v, str) and ("\0" in v or len(v) > 4000) for v in args.values()):
            raise InvalidInputError("Invalid text argument")
        if "paths" in args and (
            not 1 <= len(args["paths"]) <= 4
            or any(type(s) is not str or not s or "\0" in s or len(s) > 240 for s in args["paths"])
        ):
            raise InvalidInputError("Request one to four exact paths")
        if (
            not 0 <= args.get("offset", 0) <= 65536
            or not 1 <= args.get("start", 1) <= 65536
            or not 1 <= args.get("count", 1) <= 100
        ):
            raise InvalidInputError("Page or line range outside limits")
        identifier = item.get("id", f"call_{i}")
        proposals.append(
            ModelActionProposal(
                identifier,
                ActionProposal(tool, (canonical_json(args),)),
                f"Investigate with {tool}",
                ("Workspace evidence",),
            )
        )
        calls.append(Call(identifier, tool, args))
    frame = ModelActionFrame(identity, tuple(proposals))
    if (
        admit_action_frame(frame, REGISTRY, ProposalAuthority(identity, allowed), {}).status
        != "admitted"
    ):
        raise ScopeDeniedError("Action frame denied")
    return calls


def read_batch(
    calls: list[Call], files: dict[str, str], state: dict[str, Any], evidence: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Immutable inputs only. Results are returned in proposal order with matching IDs."""

    def read(call: Call) -> dict[str, Any]:
        a = call.args
        offset = a.get("offset", 0)
        if call.tool == "repo_state":
            return {k: state[k] for k in ("revision", "dirty", "changed")}
        if call.tool == "watch_job":
            return {"stage": state["stage"], "turn": state["turn"], **state.get("watch", {})}
        if call.tool == "lookup_evidence":
            if not 0 <= a["index"] < len(evidence):
                raise InvalidInputError("Choose a retained observation index")
            return {"observation": canonical_json(evidence[a["index"]])[:2400]}
        if call.tool == "read_files":
            if any(path not in files for path in a["paths"]):
                raise InvalidInputError("Choose a listed text file")
            start = a["start"] - 1
            rows = {}
            for path in a["paths"]:
                lines = files[path].splitlines(True)
                block = "".join(lines[start : start + a["count"]])
                rows[path] = {
                    "text": block[:2000],
                    "start": start + 1,
                    "truncated": len(block) > 2000 or start + a["count"] < len(lines),
                }
            return {"files": rows}
        if call.tool == "list_files":
            matches = sorted(files)
        elif call.tool in {"search_codebase", "find_symbol"}:
            needle = a.get("query", a.get("name", ""))
            if not needle or len(needle) > 96:
                raise InvalidInputError("Use a short nonempty search")
            if a.get("regex"):
                # Linear, deliberately small regex subset, no repetition or backreferences.
                if not re.fullmatch(r"[\w .^$|:-]+", needle):
                    raise InvalidInputError(
                        "Use literal search or simple anchors, dots and alternatives"
                    )
                pattern = needle
            else:
                pattern = re.escape(needle)
            if call.tool == "find_symbol":
                pattern = r"\b" + pattern + r"\b"
            search = re.compile(pattern)
            deadline = time.monotonic() + REGISTRY.get(call.tool).timeout_ms / 1000
            matches = []
            seen = 0
            for path, body in sorted(files.items()):
                for num, line in enumerate(body.splitlines(), 1):
                    if time.monotonic() >= deadline:
                        raise OperationTimeoutError(
                            "Search timed out. Use a narrower literal or read a specific file."
                        )
                    if search.search(line):
                        if seen >= offset:
                            if len(matches) == 20:
                                return {"items": matches, "next": offset + 20}
                            matches.append(f"{path}:{num}: {line[:160]}")
                        seen += 1
            return {"items": matches, "next": None}
        else:
            raise ScopeDeniedError("Not a read")
        return {
            "items": matches[offset : offset + 20],
            "next": offset + 20 if len(matches) > offset + 20 else None,
        }

    def work(call: Call) -> dict[str, Any]:
        try:
            return {"id": call.id, "tool": call.tool, "result": read(call)}
        except (InvalidInputError, OperationTimeoutError) as exc:
            return {
                "id": call.id,
                "tool": call.tool,
                "error": exc.code.value,
                "recovery": exc.message,
            }

    if not calls or len(calls) > 4 or any(c.tool not in READS for c in calls):
        raise ScopeDeniedError("Only bounded independent reads may run concurrently")
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(work, calls))
