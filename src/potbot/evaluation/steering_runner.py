"""Durable, resumable steering classifications through an explicit model transport."""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import RoleSuite
from potbot.evaluation.benchmark_journal import run_grid, save_json
from potbot.evaluation.steering_bench import messages_for_case, response_schema, summarise


def run_steering_model(
    *,
    directory: Path,
    suite: RoleSuite,
    model_id: str,
    revision: str,
    served_alias: str,
    generate: Callable[[list[dict[str, str]], int, dict[str, Any]], dict[str, Any]],
    progress: Callable[[int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    if not model_id or not revision or not served_alias or len(suite.cases) != 96:
        raise InvalidInputError(
            "Steering run requires explicit model and balanced-suite identities"
        )
    manifest = dict(
        schema="potbot.steering-run/2",
        model_id=model_id,
        revision=revision,
        served_alias=served_alias,
        suite_sha256=suite.identity,
        planned_observations=192,
        trials=2,
        output_tokens=32,
        temperature=0,
        optional_thinking=False,
        response_constraint="JSON schema permits either class; never the gold class alone",
        production_qualified=False,
    )
    ordering = [(case, trial) for case in suite.cases for trial in (1, 2)]
    random.Random(20261124).shuffle(ordering)
    cells = [
        dict(
            identity=dict(case_id=case.id, trial=trial),
            packet=dict(
                messages=messages_for_case(case),
                response_format=response_schema(case),
                seed=41 + trial,
                max_tokens=32,
            ),
        )
        for case, trial in ordering
    ]

    def observe(count: int) -> None:
        if progress is not None and count % 16 == 0:
            progress(count)

    result = run_grid(
        directory=directory,
        manifest=manifest,
        cells=cells,
        served_alias=served_alias,
        generate=lambda packet: generate(
            packet["messages"], packet["seed"], packet["response_format"]
        ),
        should_stop=should_stop,
        progress=observe,
    )
    summary = {
        **manifest,
        **summarise(suite, result["observations"]),
        "complete": result["complete"],
        "blocked_cells": result["blocked_cells"],
        "timing_note": "elapsed_ms includes durable pre-dispatch recording and the native tokenizer/API pipeline; model_pipeline_ms excludes journal writing. Model startup is separate. No TTFT measurement is claimed.",
    }
    save_json(directory / "summary.json", summary)
    return summary
