"""Bounded ordinary verified-source projection and no-dispatch routing; pure functions."""

import re
from typing import Any, cast

from potbot.controller.bounded_logic_projection import (
    digest,
    exact,
    integer,
    label,
    project_verified_logic,
    require,
)


def projection(
    source: dict[str, Any], value: int | str | None, reason: str | None = None
) -> dict[str, Any]:
    row = {
        "state": "verified" if value is not None else "unverified",
        "value": value,
        "source_sha256": digest(source),
        "rule": source["operation"],
    }
    if value is None:
        row["reason"] = reason
    return row


def checked_value(value: Any) -> str:
    require(
        type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,95}", value) is not None,
        "invalid text value",
    )
    return cast(str, value)


def project_text(source: object) -> dict[str, Any]:
    require(type(source) is dict, "invalid source")
    source = cast(dict[str, Any], source)
    op = source.get("operation")
    if op == "lookup_field":
        exact(source, {"operation", "fields", "requested"})
        field = label(source["requested"])
        rows = source["fields"]
        require(type(rows) is list and 0 <= len(rows) <= 12, "invalid bounded rows")
        matches = []
        for x in rows:
            exact(x, {"field", "value"})
            k = label(x["field"])
            v = checked_value(x["value"])
            if k == field:
                matches.append(v)
        return projection(
            source, matches[0] if len(matches) == 1 else None, "missing_or_ambiguous_field"
        )
    if op == "replace_token":
        exact(source, {"operation", "text", "index", "replacement"})
        text = checked_value(source["text"])
        i = integer(source["index"])
        repl = label(source["replacement"])
        require(re.fullmatch(r"[A-Za-z0-9-]+", repl) is not None, "replacement must be one token")
        words = text.split(" ")
        require(all(words), "invalid spacing")
        if not 0 <= i < len(words):
            return projection(source, None, "token_not_present")
        words[i] = repl
        return projection(source, checked_value(" ".join(words)))
    if op == "replace_digits":
        exact(source, {"operation", "code", "digits"})
        code = source["code"]
        digits = source["digits"]
        require(
            type(code) is str and re.fullmatch(r"[A-Z]{3}-[0-9]{3}", code) is not None,
            "invalid code",
        )
        require(
            type(digits) is str and re.fullmatch(r"[0-9]{3}", digits) is not None,
            "invalid replacement digits",
        )
        return projection(source, code[:4] + digits)
    if op == "lookup_record":
        exact(source, {"operation", "records", "requested_id", "requested_field"})
        ident = label(source["requested_id"])
        field = label(source["requested_field"])
        rows = source["records"]
        require(type(rows) is list and 0 <= len(rows) <= 12, "invalid records")
        ids = []
        v = None
        for row in rows:
            exact(row, {"id", "facts"})
            rid = label(row["id"])
            ids.append(rid)
            facts = row["facts"]
            require(type(facts) is dict and len(facts) <= 8, "invalid facts")
            for k, child in facts.items():
                label(k)
                checked_value(child)
            if rid == ident:
                v = facts.get(field)
        if len(ids) != len(set(ids)):
            return projection(source, None, "ambiguous_record")
        return projection(source, v, "missing_record_or_field")
    raise ValueError("unsupported text operation")


def project_math(source: object) -> dict[str, Any]:
    require(type(source) is dict, "invalid math source")
    source = cast(dict[str, Any], source)
    exact(source, {"operation", "operands"})
    op = source["operation"]
    o = source["operands"]
    require(type(o) is list and 1 <= len(o) <= 3, "invalid operands")
    o = [integer(x) for x in o]
    if op == "multiply_subtract" and len(o) == 3:
        v = o[0] * o[1] - o[2]
    elif op == "multiply_add" and len(o) == 3:
        v = o[0] * o[1] + o[2]
    elif op in ("exact_divide", "exact_percent") and len(o) == 2:
        x, y = (o[0], o[1]) if op == "exact_divide" else (o[0] * o[1], 100)
        if y == 0 or x % y:
            return projection(source, None, "nonexact_or_undefined")
        v = x // y
    else:
        raise ValueError("unsupported arithmetic operation")
    require(-(10**9) <= v <= 10**9, "answer outside supported integer range")
    return projection(source, v)


def project_source(kind: str, source: object) -> dict[str, Any]:
    if kind == "arithmetic":
        return project_math(source)
    if kind == "text":
        return project_text(source)
    if kind == "logic":
        return project_verified_logic(source)
    raise ValueError("unadmitted source kind")
