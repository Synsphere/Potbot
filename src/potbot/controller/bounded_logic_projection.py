"""Deterministic bounded supplied-data logic projection; no model or external evidence."""

import hashlib
import json
import re
from typing import Any, cast


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def exact(obj: Any, fields: set[str]) -> None:
    require(isinstance(obj, dict) and set(obj) == set(fields), "invalid object fields")


def label(value: Any) -> str:
    require(
        type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,31}", value) is not None,
        "invalid label",
    )
    return cast(str, value)


def integer(value: Any) -> int:
    require(type(value) is int and -(10**8) <= value <= 10**8, "invalid exact integer")
    return cast(int, value)


def distinct(items: Any) -> list[str]:
    require(type(items) is list and 1 <= len(items) <= 12, "invalid bounded list")
    vals = [label(x) for x in items]
    require(len(set(vals)) == len(vals), "duplicate label")
    return vals


def result(source: dict[str, Any], values: list[str], reason: str) -> dict[str, Any]:
    if len(values) == 1:
        return {
            "state": "verified",
            "value": values[0],
            "source_sha256": digest(source),
            "rule": source["operation"],
        }
    return {
        "state": "unverified",
        "value": None,
        "source_sha256": digest(source),
        "rule": source["operation"],
        "reason": reason,
    }


def project_verified_logic(source: object) -> dict[str, Any]:
    require(isinstance(source, dict), "invalid source")
    source = cast(dict[str, Any], source)
    op = source.get("operation")
    if op == "unique_match":
        exact(source, {"operation", "records", "required"})
        req = source["required"]
        require(type(req) is dict and 1 <= len(req) <= 4, "invalid required attributes")
        for k, v in req.items():
            label(k)
            label(v)
        records = source["records"]
        require(type(records) is list and 1 <= len(records) <= 12, "invalid records")
        ids = []
        matches = []
        incomplete = False
        for x in records:
            exact(x, {"id", "attributes"})
            ident = label(x["id"])
            ids.append(ident)
            attrs = x["attributes"]
            require(type(attrs) is dict and set(attrs) <= set(req), "unsupported attribute")
            for k, v in attrs.items():
                label(k)
                label(v)
            if any(k in attrs and attrs[k] != v for k, v in req.items()):
                continue
            if set(attrs) != set(req):
                incomplete = True
                continue
            matches.append(ident)
        distinct(ids)
        if incomplete:
            return result(source, [], "insufficient_attributes")
        return result(source, matches, "not_unique")
    if op == "unique_order":
        exact(source, {"operation", "items", "before", "rank"})
        items = distinct(source["items"])
        rank = integer(source["rank"])
        require(0 <= rank < len(items), "rank out of range")
        links = source["before"]
        require(
            type(links) is list and len(links) <= len(items) * (len(items) - 1), "invalid edges"
        )
        edges = set()
        for pair in links:
            require(type(pair) is list and len(pair) == 2, "invalid edge")
            x, y = map(label, pair)
            require(
                x in items and y in items and x != y and (x, y) not in edges,
                "invalid or duplicate edge",
            )
            edges.add((x, y))
        remain = set(items)
        ordered = []
        while remain:
            eligible = {x for x in remain if not any(y == x and z in remain for z, y in edges)}
            if len(eligible) != 1:
                return result(source, [], "cyclic_or_ambiguous_order")
            x = eligible.pop()
            ordered.append(x)
            remain.remove(x)
        return result(source, [ordered[rank]], "not_unique")
    if op == "unique_min_eligible":
        exact(source, {"operation", "records", "minimum_capacity"})
        minimum = integer(source["minimum_capacity"])
        require(minimum >= 0, "negative capacity")
        records = source["records"]
        require(type(records) is list and 1 <= len(records) <= 12, "invalid records")
        ids = []
        eligible = []
        for x in records:
            exact(x, {"id", "capacity", "cost"})
            ident = label(x["id"])
            ids.append(ident)
            cap = integer(x["capacity"])
            cost = integer(x["cost"])
            require(cap >= 0 and cost >= 0, "negative input")
            if cap >= minimum:
                eligible.append((cost, ident))
        distinct(ids)
        if not eligible:
            return result(source, [], "no_eligible_record")
        low = min(x[0] for x in eligible)
        return result(source, [id for cost, id in eligible if cost == low], "tied_minimum")
    raise ValueError("unsupported operation")
