"""Append-only model observations with explicit, non-replaying resume semantics."""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from potbot.domain.errors import StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.tools.temporary import allocate_file


class CheckpointRequested(Exception):
    """Stop between committed cells; the caller still owns runtime shutdown."""


def save_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, staged = allocate_file(path.parent, prefix=".benchmark-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def run_grid(
    *,
    directory: Path,
    manifest: dict[str, Any],
    cells: Iterable[dict[str, Any]],
    served_alias: str,
    generate: Callable[[dict[str, Any]], dict[str, Any]],
    should_stop: Callable[[], bool] | None = None,
    progress: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Retain a request before dispatch; skip committed and unresolved cells.

    An unresolved prior request is never regenerated. Other unstarted cells can
    run on the next launch; completion remains false until the hold is resolved.
    """
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "manifest.json"
    if manifest_path.exists():
        if json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
            raise StateMismatchError("Benchmark manifest changed; retain its existing evidence")
    else:
        if (directory / "journal.jsonl").exists():
            raise StateMismatchError("Benchmark journal has no owning manifest")
        save_json(manifest_path, manifest)
    planned = {}
    for cell in cells:
        key = content_hash(cell["identity"])
        if key in planned:
            raise StateMismatchError("Duplicate planned benchmark cell")
        planned[key] = cell
    requested = {}
    completed = {}
    held = set()
    path = directory / "journal.jsonl"
    if path.exists():
        raw_journal = path.read_bytes()
        if raw_journal and not raw_journal.endswith(b"\n"):
            raise StateMismatchError(
                "Benchmark journal lacks a committed line ending; reconcile before appending"
            )
        for number, line in enumerate(raw_journal.decode("utf-8").splitlines(), 1):
            try:
                record = json.loads(line)
            except ValueError as error:
                raise StateMismatchError(
                    f"Benchmark journal line {number} needs reconciliation"
                ) from error
            key = record["cell_key"]
            if key not in planned or record["request_sha256"] != content_hash(
                planned[key]["packet"]
            ):
                raise StateMismatchError("Recorded benchmark input differs from the pinned plan")
            if any(record.get(name) != value for name, value in planned[key]["identity"].items()):
                raise StateMismatchError("Recorded benchmark cell identity differs")
            if record["phase"] == "possibly_dispatched":
                if any(record.get(name) != value for name, value in planned[key]["packet"].items()):
                    raise StateMismatchError("Recorded benchmark request body differs")
                if key in requested:
                    raise StateMismatchError("Duplicate benchmark dispatch")
                requested[key] = record
            elif record["phase"] == "terminal":
                if key not in requested or key in completed or key in held:
                    raise StateMismatchError("Benchmark response has no unique dispatch")
                if record["response"].get("model") != served_alias:
                    raise StateMismatchError("Recorded response model identity differs")
                if (
                    type(record["elapsed_ms"]) not in (int, float)
                    or not math.isfinite(record["elapsed_ms"])
                    or record["elapsed_ms"] < 0
                ):
                    raise StateMismatchError("Recorded response latency is unavailable")
                choices = record["response"].get("choices", [])
                if (
                    len(choices) != 1
                    or not isinstance(record.get("raw"), str)
                    or record["raw"] != choices[0]["message"].get("content")
                ):
                    raise StateMismatchError(
                        "Recorded response text differs from its observed response"
                    )
                completed[key] = record
            elif record["phase"] == "dispatch_requires_reconciliation":
                if key not in requested or key in completed or key in held:
                    raise StateMismatchError("Invalid benchmark hold")
                held.add(key)
            else:
                raise StateMismatchError("Unknown benchmark journal phase")
    held.update(requested.keys() - completed.keys())
    with path.open("a", encoding="utf-8") as stream:

        def retain(value: dict[str, Any]) -> None:
            stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        for key, cell in planned.items():
            if key in completed or key in held:
                continue
            if should_stop is not None and should_stop():
                raise CheckpointRequested
            common = {
                "cell_key": key,
                "request_sha256": content_hash(cell["packet"]),
                **cell["identity"],
            }
            started = time.perf_counter()
            retain({"phase": "possibly_dispatched", **common, **cell["packet"]})
            pipeline_started = time.perf_counter()
            response = None
            try:
                response = generate(cell["packet"])
                pipeline_ms = 1000 * (time.perf_counter() - pipeline_started)
                if response.get("model") != served_alias:
                    raise StateMismatchError("Benchmark response model identity does not match")
                choices = response.get("choices", [])
                if len(choices) != 1 or not isinstance(choices[0]["message"].get("content"), str):
                    raise StateMismatchError("Benchmark response lacks unambiguous observed text")
                record = {
                    "phase": "terminal",
                    **common,
                    "response": response,
                    "raw": choices[0]["message"]["content"],
                    "elapsed_ms": 1000 * (time.perf_counter() - started),
                    "model_pipeline_ms": pipeline_ms,
                }
                retain(record)
                completed[key] = record
            except Exception as error:
                retain(
                    {
                        "phase": "dispatch_requires_reconciliation",
                        **common,
                        "error_type": type(error).__name__,
                        "observed_response": response,
                    }
                )
                raise
            if progress is not None:
                progress(len(completed))
    return {
        "observations": list(completed.values()),
        "blocked_cells": [planned[key]["identity"] for key in sorted(held)],
        "complete": len(completed) == len(planned),
        "planned_observations": len(planned),
    }
