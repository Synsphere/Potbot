"""Versioned central-slot parser and verified deterministic renderer. No fixture data."""

import json
import re
from typing import Any


def canon(x: Any) -> bytes:
    return json.dumps(
        x, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate JSON key")
        d[k] = v
    return d


def invalid(x: str) -> Any:
    raise ValueError("nonfinite JSON")


def parse_slot(raw: object, finish: object, requested_field: str, typ: str) -> dict[str, Any]:
    if finish != "stop" or not isinstance(raw, str) or not 1 <= len(raw.encode("utf-8")) <= 512:
        raise ValueError("bad terminal/output bound")
    slot = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(slot, dict) or set(slot) != {"status", "answer", "missing_field"}:
        raise ValueError("wrong fields")
    if slot["status"] == "answered":
        if slot["missing_field"] is not None:
            raise ValueError("inconsistent answer fields")
        val = slot["answer"]
        if typ == "integer":
            if type(val) is not int or not -(10**9) <= val <= 10**9:
                raise ValueError("wrong integer")
        elif typ == "string":
            if type(val) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,95}", val) is None:
                raise ValueError("wrong bounded string")
        else:
            raise ValueError("unadmitted type")
    elif slot["status"] == "unknown":
        if slot["answer"] is not None or slot["missing_field"] != requested_field:
            raise ValueError("wrong missing field")
    else:
        raise ValueError("wrong status")
    return slot


def verify_and_render(raw: object, finish: object, reference: dict[str, Any]) -> str:
    # The reference is a development oracle here; production ONLY a separate trusted
    # deterministic evidence/context verifier may supply its equivalent slot. Never render
    # unverified answer or substitute reference for a mismatched candidate.
    slot = parse_slot(raw, finish, reference["requested_field"], reference["kind"])
    if canon(slot) != canon(reference["verified_slot"]):
        raise ValueError("central slot does not match independent verified value")
    frame = reference["renderer_frame"]
    if type(frame) is not str:
        raise ValueError("invalid renderer template")
    if slot["status"] == "answered":
        if frame.count("{value}") != 1:
            raise ValueError("invalid renderer template")
        rendered = frame.replace("{value}", str(slot["answer"]))
    else:
        if "{" in frame or "}" in frame:
            raise ValueError("invalid unknown renderer")
        rendered = frame
    if (
        not rendered.endswith(".")
        or rendered.count(".") != 1
        or "[" in rendered
        or "]" in rendered
        or any(c in rendered for c in "\r\n\t{}")
    ):
        raise ValueError("renderer violation")
    return rendered


def grade(raw: object, finish: object, reference: dict[str, Any]) -> bool:
    try:
        verify_and_render(raw, finish, reference)
    except (ValueError, TypeError, UnicodeError):
        return False
    return True
