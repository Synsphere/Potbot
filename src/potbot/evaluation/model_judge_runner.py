"""Two paired judge prompts over the same fixed anonymous candidate corpus."""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.benchmark_journal import run_grid, save_json
from potbot.evaluation.model_judge_bench import (
    PROFILES,
    messages_for_case,
    response_schema,
    summarise,
)


def run_model_judge(
    *,
    directory: Path,
    catalog: dict[str, Any],
    model_id: str,
    revision: str,
    served_alias: str,
    generate: Callable[[dict[str, Any]], dict[str, Any]],
    should_stop: Callable[[], bool] | None = None,
    progress: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    manifest = {
        "schema": "potbot.single-response-judge-run/1",
        "model_id": model_id,
        "revision": revision,
        "served_alias": served_alias,
        "catalog_sha256": content_hash(catalog),
        "planned_observations": 70,
        "profiles": list(PROFILES),
        "score_output_tokens": 32,
        "written_output_tokens": 512,
        "temperature": 0,
        "optional_thinking": False,
        "production_qualified": False,
    }
    cases = list(catalog["cases"])
    random.Random(20261125).shuffle(cases)
    cells = []
    for index, item in enumerate(cases):
        profiles = list(PROFILES)
        if index % 2:
            profiles.reverse()
        for profile in profiles:
            cells.append(
                {
                    "identity": {"case_id": item["id"], "profile": profile},
                    "packet": {
                        "messages": messages_for_case(item, profile),
                        "response_format": response_schema(item, profile),
                        "seed": 42,
                        "max_tokens": 32 if profile == "score_only" else 512,
                    },
                }
            )
    result = run_grid(
        directory=directory,
        manifest=manifest,
        cells=cells,
        served_alias=served_alias,
        generate=generate,
        should_stop=should_stop,
        progress=progress,
    )
    summary = {
        **manifest,
        **summarise(catalog, result["observations"]),
        "complete": result["complete"],
        "blocked_cells": result["blocked_cells"],
    }
    save_json(directory / "summary.json", summary)
    return summary
