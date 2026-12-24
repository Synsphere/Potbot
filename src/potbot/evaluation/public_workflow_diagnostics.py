"""Compare pinned public synthetic CPU receipts, without loading a model client."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.public_workflow_cases import SOURCE_CASES_SHA256, build_cases

SCHEMA = "samba-ollama-v1"
_MAX_PLAN_BYTES = 64 * 1024
_MAX_RECEIPT_BYTES = 2 * 1024 * 1024
_MAX_LINE_BYTES = 8192
_MAX_MODELS = 16
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_OUTCOME = Literal[
    "correct", "valid_wrong", "invalid_answer", "truncated", "transport_error", "execution_error"
]
_RESPONSES = frozenset(("correct", "valid_wrong", "invalid_answer", "truncated"))
_TRANSPORT_ERRORS = frozenset(
    (
        "HTTPStatusError",
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ConnectError",
        "ReadError",
        "WriteError",
        "CloseError",
        "RemoteProtocolError",
        "LocalProtocolError",
        "NetworkError",
        "TimeoutException",
        "TransportError",
        "ProxyError",
        "UnsupportedProtocol",
        "DecodingError",
        "TooManyRedirects",
    )
)
_OPTION_NAMES = frozenset(
    ("num_ctx", "num_gpu", "num_predict", "num_thread", "seed", "temperature")
)
_PLAN_NAMES = frozenset(
    (
        "case_source_digest",
        "cases_per_model",
        "screen_cases_per_model",
        "models",
        "options",
        "mode",
        "pid",
        "viability_gate",
    )
)
_COMMON_ROW = frozenset(
    (
        "model",
        "manifest",
        "index",
        "case",
        "category",
        "phase",
        "pass",
        "status",
        "cold_load",
        "latency_s",
    )
)
_RESPONSE_ROW = frozenset(
    (
        "size_vram",
        "finish",
        "truncated",
        "escaped_thinking",
        "output_tokens",
        "input_tokens",
        "load_seconds",
        "generation_seconds",
        "valid_answer",
    )
)
_ERROR_ROW = frozenset(("error", "http_status"))


@dataclass(frozen=True, slots=True)
class _Receipt:
    outcome: _OUTCOME
    latency: float | None
    cold: bool
    vram: int | None


@dataclass(frozen=True, slots=True)
class _Run:
    model: str
    manifest: str
    options: dict[str, Any]
    think_flag: bool | Literal["omitted"]
    rows: dict[str, _Receipt]
    ignored_tail: bool


def _invalid(reason: str) -> InvalidInputError:
    return InvalidInputError("Invalid public workflow comparison receipt: " + reason)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _invalid("duplicate JSON field")
        result[key] = value
    return result


def _document(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, ValueError, RecursionError):
        raise _invalid("invalid UTF-8 JSON") from None


def _read(path: Path, maximum: int, *, optional: bool = False) -> bytes:
    try:
        with path.open("rb") as stream:
            snap = os.fstat(stream.fileno())
            if not stat.S_ISREG(snap.st_mode) or snap.st_size > maximum:
                raise _invalid("file exceeds its bound or is not a regular file")
            data = stream.read(snap.st_size)
            if len(data) != snap.st_size:
                raise _invalid("file shrank during snapshot")
            return data
    except FileNotFoundError:
        if optional:
            return b""
        raise


def _number(value: Any, *, maximum: float) -> float:
    if type(value) not in (int, float) or not 0 <= value <= maximum or not math.isfinite(value):
        raise _invalid("numeric telemetry")
    return float(value)


def _integer(value: Any, *, maximum: int) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise _invalid("integer metadata")
    return value


def _read_plan(run: Path, cases: list[dict[str, Any]]) -> dict[str, Any]:
    plan = _document(_read(run / "plan.json", _MAX_PLAN_BYTES))
    if (
        not isinstance(plan, dict)
        or set(plan) != _PLAN_NAMES
        or type(plan["cases_per_model"]) is not int
        or plan["cases_per_model"] != len(cases)
        or not isinstance(plan["case_source_digest"], str)
        or not _DIGEST.fullmatch(plan["case_source_digest"])
    ):
        raise _invalid("plan schema")
    if not 1 <= _integer(plan["screen_cases_per_model"], maximum=len(cases)) <= len(cases):
        raise _invalid("screen size")
    models = plan["models"]
    if not isinstance(models, dict) or not 1 <= len(models) <= _MAX_MODELS:
        raise _invalid("model plan")
    for model, descriptor in models.items():
        if (
            not _ID.fullmatch(model)
            or not isinstance(descriptor, dict)
            or set(descriptor) != {"digest", "think_flag"}
            or not isinstance(descriptor["digest"], str)
            or not _DIGEST.fullmatch(descriptor["digest"])
            or (descriptor["think_flag"] is not False and descriptor["think_flag"] != "omitted")
        ):
            raise _invalid("model identity or thinking mode")
    options = plan["options"]
    if not isinstance(options, dict) or set(options) != _OPTION_NAMES:
        raise _invalid("generation options")
    if (
        _integer(options["num_gpu"], maximum=0) != 0
        or not _integer(options["num_ctx"], maximum=1_048_576)
        or not _integer(options["num_predict"], maximum=65_536)
        or not _integer(options["num_thread"], maximum=2048)
    ):
        raise _invalid("generation configuration")
    _integer(options["seed"], maximum=2**32 - 1)
    _number(options["temperature"], maximum=10)
    return plan


def _read_rows(
    data: bytes, plan: dict[str, Any], model: str, cases: list[dict[str, Any]]
) -> tuple[dict[str, _Receipt], bool]:
    if model not in plan["models"]:
        raise _invalid("selected model not in plan")
    tail = bool(data and not data.endswith(b"\n"))
    lines = data.split(b"\n")[:-1]
    if len(lines) > len(cases) * len(plan["models"]):
        raise _invalid("too many receipts")
    seen: set[tuple[str, str]] = set()
    result: dict[str, _Receipt] = {}
    for raw in lines:
        if not raw or len(raw) > _MAX_LINE_BYTES:
            raise _invalid("receipt line size")
        row = _document(raw)
        if not isinstance(row, dict) or not _COMMON_ROW <= set(row):
            raise _invalid("receipt fields")
        rmodel = row["model"]
        if not isinstance(rmodel, str) or rmodel not in plan["models"]:
            raise _invalid("receipt has unplanned model")
        if row["manifest"] != plan["models"][rmodel]["digest"]:
            raise _invalid("manifest mismatch")
        idx = _integer(row["index"], maximum=len(cases) - 1)
        source = cases[idx]
        if (
            row["case"] != source["id"]
            or row["category"] != source["category"]
            or row["phase"]
            != ("screen" if idx < plan["screen_cases_per_model"] else "continuation")
            or type(row["pass"]) is not bool
            or type(row["cold_load"]) is not bool
        ):
            raise _invalid("case, phase, or flags mismatch")
        key = (rmodel, source["id"])
        if key in seen:
            raise _invalid("duplicate model/case receipt")
        seen.add(key)
        latency = None if row["latency_s"] is None else _number(row["latency_s"], maximum=86_400)
        vram = None
        outcome: _OUTCOME
        if row["status"] == "completed":
            if set(row) != _COMMON_ROW | _RESPONSE_ROW:
                raise _invalid("response fields")
            if not all(
                type(row[k]) is bool for k in ("truncated", "escaped_thinking", "valid_answer")
            ):
                raise _invalid("response flags")
            if row["finish"] not in (None, "stop", "length", "unload"):
                raise _invalid("response finish marker")
            if row["truncated"] != (row["finish"] == "length"):
                raise _invalid("response length mismatch")
            if (row["valid_answer"] and (row["truncated"] or row["escaped_thinking"])) or (
                row["pass"] and not row["valid_answer"]
            ):
                raise _invalid("contradictory answer scores")
            if row["size_vram"] is not None:
                vram = _integer(row["size_vram"], maximum=0)
            for k in ("input_tokens", "output_tokens"):
                if row[k] is not None:
                    _integer(row[k], maximum=1_048_576)
            for k in ("load_seconds", "generation_seconds"):
                if row[k] is not None:
                    _number(row[k], maximum=86_400)
            if row["truncated"]:
                outcome = "truncated"
            elif row["pass"]:
                outcome = "correct"
            elif row["valid_answer"]:
                outcome = "valid_wrong"
            else:
                outcome = "invalid_answer"
        elif row["status"] == "error":
            if (
                set(row) != _COMMON_ROW | _ERROR_ROW
                or row["pass"]
                or (not isinstance(row["error"], str) or not _ID.fullmatch(row["error"]))
            ):
                raise _invalid("error fields")
            status = row["http_status"]
            if status is not None and not 400 <= _integer(status, maximum=599):
                raise _invalid("error HTTP status")
            outcome = "transport_error" if row["error"] in _TRANSPORT_ERRORS else "execution_error"
        else:
            raise _invalid("unrecognized receipt status")
        if rmodel == model:
            result[source["id"]] = _Receipt(outcome, latency, row["cold_load"], vram)
    return result, tail


def _run(data: bytes, plan: dict[str, Any], model: str, cases: list[dict[str, Any]]) -> _Run:
    rows, tail = _read_rows(data, plan, model, cases)
    descriptor = plan["models"][model]
    return _Run(model, descriptor["digest"], plan["options"], descriptor["think_flag"], rows, tail)


def _lane(run: _Run, planned: int) -> dict[str, Any]:
    values = run.rows.values()
    c: Counter[str] = Counter(row.outcome for row in values)
    totals = {
        k: c[k]
        for k in (
            "correct",
            "valid_wrong",
            "invalid_answer",
            "truncated",
            "transport_error",
            "execution_error",
        )
    }
    result: dict[str, Any] = {
        "model": run.model,
        "manifest": run.manifest,
        "options": run.options,
        "think_flag": run.think_flag,
        "attempted": len(run.rows),
        "missing": planned - len(run.rows),
        **totals,
        "ignored_uncommitted_tail": run.ignored_tail,
    }
    perf = {}
    for cold in (True, False):
        times = [
            row.latency
            for row in values
            if row.outcome in _RESPONSES and row.cold == cold and row.latency is not None
        ]
        if times:
            perf["cold" if cold else "warm"] = {
                "observed_count": len(times),
                "median_seconds": statistics.median(times),
            }
    vram = [row.vram for row in values if row.vram is not None]
    if vram:
        perf["cpu_residency"] = {"observed_count": len(vram), "observed_vram_bytes": 0}
    if perf:
        result["observed_performance"] = perf
    return result


def compare_public_workflow_runs(
    left_run: Path, left_model: str, right_run: Path, right_model: str
) -> dict[str, Any]:
    """Compare only exact common source cases; never infer, route, or return payloads."""
    cases = build_cases()
    corpus = content_hash(cases)
    if corpus != SOURCE_CASES_SHA256:
        raise _invalid("local public corpus integrity")
    lp = _read_plan(left_run, cases)
    rp = lp if left_run == right_run else _read_plan(right_run, cases)
    if lp["case_source_digest"] != rp["case_source_digest"]:
        raise _invalid("unlike corpus digests")
    if lp["case_source_digest"] != corpus:
        raise _invalid("unsupported corpus digest")
    ld = _read(left_run / "results.jsonl", _MAX_RECEIPT_BYTES, optional=True)
    rd = (
        ld
        if left_run == right_run
        else _read(right_run / "results.jsonl", _MAX_RECEIPT_BYTES, optional=True)
    )
    left = _run(ld, lp, left_model, cases)
    right = _run(rd, rp, right_model, cases)
    common = left.rows.keys() & right.rows.keys()
    paired: Counter[tuple[bool, bool]] = Counter()
    for key in common:
        a = left.rows[key].outcome
        b = right.rows[key].outcome
        if a not in _RESPONSES or b not in _RESPONSES:
            continue
        paired[a == "correct", b == "correct"] += 1
    matched = sum(paired.values())
    return {
        "schema": SCHEMA,
        "case_source_digest": corpus,
        "planned_cases": len(cases),
        "common_attempted_cases": len(common),
        "common_scored_responses": matched,
        "common_attempts_without_two_responses": len(common) - matched,
        "paired_correctness": {
            "both_correct": paired[True, True],
            "left_only_correct": paired[True, False],
            "right_only_correct": paired[False, True],
            "neither_correct": paired[False, False],
        },
        "same_recorded_generation_options": left.options == right.options,
        "left": _lane(left, len(cases)),
        "right": _lane(right, len(cases)),
        "network_started": False,
        "qualified": False,
    }
