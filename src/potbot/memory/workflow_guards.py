"""Constrained, deterministic predicate and target formats for workflow applicability."""

from __future__ import annotations

import re
from typing import Any

from potbot.domain.errors import InvalidInputError

EVALUATOR = "potbot-workflow-applicability/v1"
PIN_NAMES = ("state", "environment", "contract")
MODES = {"exact_state", "dependency_guarded", "project_convention", "general_procedure"}
_KEY = re.compile(r"(?:version|file|interface|environment|contract)/[a-zA-Z0-9_@.+/-]{1,150}")
_OPERATOR = re.compile(r"[a-z][a-z0-9_]{0,31}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_TARGET = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def target_key(value: object) -> str:
    if not isinstance(value, str) or len(value) > 80 or not _TARGET.fullmatch(value):
        raise InvalidInputError("Applicability target must use a bounded lowercase slug")
    return value


def _pins(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != set(PIN_NAMES):
        raise InvalidInputError("Supply exact state, environment and contract digests")
    if any(not isinstance(v, str) or not _SHA256.fullmatch(v) for v in value.values()):
        raise InvalidInputError("Applicability pins must be lowercase SHA-256 digests")
    return {key: value[key] for key in PIN_NAMES}


def _dependency(key: object) -> str:
    if (
        not isinstance(key, str)
        or not _KEY.fullmatch(key)
        or any(part in {"", ".", ".."} for part in key.split("/"))
    ):
        raise InvalidInputError("Invalid workflow applicability dependency key")
    return key


def _value(key: str, value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 200
        or value != value.strip()
        or any(ord(char) < 32 or ord(char) > 126 for char in value)
    ):
        raise InvalidInputError("Guard values must be bounded printable strings")
    if key.startswith("file/") and not _SHA256.fullmatch(value):
        raise InvalidInputError("File guards require exact SHA-256 digests")
    return value


def parse_manifest(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"pins", "facts"}:
        raise InvalidInputError("Target observation requires pins and an explicit facts mapping")
    facts = value["facts"]
    if not isinstance(facts, dict) or len(facts) > 64:
        raise InvalidInputError("Target facts must be a bounded mapping")
    return {
        "pins": _pins(value["pins"]),
        "facts": {_dependency(k): None if v is None else _value(k, v) for k, v in facts.items()},
    }


def parse_guard(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"mode", "pins", "predicates"}:
        raise InvalidInputError("Workflow guard requires a mode, pins and predicates")
    mode = value["mode"]
    if not isinstance(mode, str) or mode not in MODES:
        raise InvalidInputError("Unknown workflow applicability mode")
    pins = _pins(value["pins"]) if mode == "exact_state" else None
    if mode != "exact_state" and value["pins"] is not None:
        raise InvalidInputError("Explicit target pins require exact_state mode")
    predicates = value["predicates"]
    if not isinstance(predicates, list) or not 1 <= len(predicates) <= 32:
        raise InvalidInputError("A guard requires between one and 32 checked preconditions")
    clauses: dict[str, dict[str, str]] = {}
    for predicate in predicates:
        if not isinstance(predicate, dict) or set(predicate) != {"key", "op", "value"}:
            raise InvalidInputError("A predicate requires a dependency key, operator and value")
        key = _dependency(predicate["key"])
        op = predicate["op"]
        if not isinstance(op, str) or not _OPERATOR.fullmatch(op) or key in clauses:
            raise InvalidInputError("Invalid predicate operator or duplicate dependency")
        clauses[key] = {"key": key, "op": op, "value": _value(key, predicate["value"])}
    if mode == "project_convention" and not any(key.startswith("contract/") for key in clauses):
        raise InvalidInputError("A project convention requires a guarded contract feature")
    return {"mode": mode, "pins": pins, "predicates": [clauses[key] for key in sorted(clauses)]}


def dependencies(guard: dict[str, Any]) -> list[dict[str, str]]:
    extra = [
        {"key": f"target/{key}", "op": "eq", "value": digest}
        for key, digest in (guard["pins"] or {}).items()
    ]
    return sorted(guard["predicates"] + extra, key=lambda row: row["key"])


def observations(manifest: dict[str, Any]) -> dict[str, str | None]:
    return {
        **manifest["facts"],
        **{f"target/{key}": digest for key, digest in manifest["pins"].items()},
    }


def evaluate(
    clauses: list[dict[str, str]], observed: dict[str, str | None]
) -> tuple[str, list[dict[str, str]]]:
    reasons = []
    for clause in clauses:
        key = clause["key"]
        actual = observed.get(key)
        if clause["op"] != "eq":
            reason = "unsupported_operator"
        elif actual is None:
            reason = "observation_unavailable"
        elif actual != clause["value"]:
            reason = "value_mismatch"
        else:
            reason = "matched"
        reasons.append({"key": key, "reason": reason})
    names = {reason["reason"] for reason in reasons}
    if names - {"matched", "value_mismatch"}:
        return "unknown_requires_check", reasons
    if "value_mismatch" in names:
        return "inapplicable", reasons
    return "applicable", reasons
