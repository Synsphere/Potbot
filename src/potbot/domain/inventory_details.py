"""Bounded public metadata contract; declarations never confer runtime authority."""

from __future__ import annotations

import re
from typing import Any

SCHEMA = "potbot-inventory-details/v1"
STATES = {"missing", "observed", "invalid", "unavailable", "limited"}
FORMATS = {"gguf", "safetensors", "onnx", "pytorch_bin"}
TOKEN = r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,99}"
FILE = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}"


def token(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(TOKEN, value):
        raise ValueError("Invalid public metadata token")
    return value


def integer(value: Any, maximum: int = 2**31 - 1) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("Invalid public metadata count")
    return value


def _names(value: Any, maximum: int, pattern: str = TOKEN) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > maximum
        or any(not isinstance(item, str) or not re.fullmatch(pattern, item) for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError("Invalid public metadata names")
    return list(value)


def _choice(value: Any, choices: set[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Invalid public metadata state")
    return value


def _bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError("Invalid public metadata limit flag")
    return value


def project_metadata(raw: Any, kind: str) -> dict[str, Any]:
    """Project allowlisted fields, rejecting malformed counts and readiness claims."""
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or raw.get("kind") != kind:
        raise ValueError("Invalid inventory metadata schema")
    base = {"schema": SCHEMA, "kind": kind}
    if kind == "models":
        files = raw["fileSet"]
        if not isinstance(files, dict):
            raise ValueError("Invalid file set")
        state = _choice(
            files["status"], {"not_indexed", "complete", "incomplete", "not_listed", "unknown"}
        )
        index = _choice(files["indexStatus"], STATES)
        expected = None if files["expectedFiles"] is None else integer(files["expectedFiles"], 256)
        present = None if files["presentFiles"] is None else integer(files["presentFiles"], 256)
        missing = _names(files["missingFiles"], 16, FILE)
        truncated = _bool(files["missingFilesTruncated"])
        if state in {"complete", "incomplete"}:
            if (
                index != "observed"
                or expected is None
                or present is None
                or not 1 <= expected
                or present > expected
            ):
                raise ValueError("Invalid file set counts")
            difference = expected - present
            if (
                state != ("incomplete" if difference else "complete")
                or len(missing) != min(16, difference)
                or truncated != (difference > 16)
            ):
                raise ValueError("Inconsistent file set completeness")
        elif expected is not None or present is not None or missing or truncated:
            raise ValueError("Unobserved file set has counts")
        elif state != (
            "not_indexed"
            if index == "missing"
            else "not_listed"
            if index == "observed"
            else "unknown"
        ):
            raise ValueError("Inconsistent file set state")
        return {
            **base,
            "format": _choice(raw["format"], FORMATS),
            "configStatus": _choice(raw["configStatus"], STATES),
            "modelType": None if raw["modelType"] is None else token(raw["modelType"]),
            "architectures": _names(raw["architectures"], 8),
            "dtype": None if raw["dtype"] is None else token(raw["dtype"]),
            "contextTokens": None
            if raw["contextTokens"] is None
            else integer(raw["contextTokens"]),
            "quantizationMethod": None
            if raw["quantizationMethod"] is None
            else token(raw["quantizationMethod"]),
            "quantizationBits": None
            if raw["quantizationBits"] is None
            else integer(raw["quantizationBits"], 64),
            "fileSet": {
                "indexStatus": index,
                "status": state,
                "expectedFiles": expected,
                "presentFiles": present,
                "missingFiles": missing,
                "missingFilesTruncated": truncated,
            },
        }
    if kind == "tools":
        python = raw["requiresPython"]
        if python is not None and (
            not isinstance(python, str) or not re.fullmatch(r"[<>=!~0-9.*,+ ()-]{1,120}", python)
        ):
            raise ValueError("Invalid Python version declaration")
        return {
            **base,
            "metadataStatus": _choice(raw["metadataStatus"], {"observed", "limited"}),
            "requiresPython": python,
            "dependencyNames": _names(raw["dependencyNames"], 32),
            "dependenciesTruncated": _bool(raw["dependenciesTruncated"]),
            "entryPointsStatus": _choice(raw["entryPointsStatus"], STATES),
            "consoleScripts": _names(raw["consoleScripts"], 24, r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}"),
            "guiScripts": _names(raw["guiScripts"], 24, r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}"),
            "entryPointsTruncated": _bool(raw["entryPointsTruncated"]),
        }
    raise ValueError("Unknown inventory metadata kind")
