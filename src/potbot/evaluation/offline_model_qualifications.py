"""Inspect offline-passed specialization records without requiring installation.

This catalogue is an audit view, not the live admission registry. It cannot
grant providers, transfer qualification to different weights or qualify runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from potbot.domain.model_specialization import MODEL_ROLES
from potbot.evaluation.qualification_scope_catalogue import new_scope_cells

SCHEMA = "potbot-offline-qualification-catalogue-v1"
# Proposed audit-only specialities. Do not add these to MODEL_ROLES or the
# live router without independent admission. Vision is owned by PixelCue.
EXPANDED_AUDIT_ROLES = (
    *MODEL_ROLES,
    "free_text_synthesis",
    "tool_invocation",
    "browser_gui_operation",
    "failure_recovery",
    "context_memory_management",
    "evidence_verification",
    "workflow_decomposition",
    "training_data_curation",
    "ocr_text",
    "ocr_spatial",
    "object_detection",
    "layout_understanding",
    "semantic_vision",
    "vision_grounded_action",
    "document_understanding",
    "audio_understanding",
    "code_patch_generation",
    "debugging",
    "code_review",
)
POLICY = {"simple": (563, 0.99), "standard": (110, 0.95), "complex": (53, 0.90)}
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")
Z = 1.959963984540054
MAX_BYTES = 1024 * 1024


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate catalogue field")
        result[key] = value
    return result


def _sha(value: object) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 1024


def _wilson(passed: int, count: int) -> float:
    rate = passed / count
    z2 = Z * Z
    return (
        rate + z2 / (2 * count) - Z * math.sqrt((rate * (1 - rate) + z2 / (4 * count)) / count)
    ) / (1 + z2 / count)


def validate_catalogue(document: object) -> list[dict[str, Any]]:
    """Validate the recorded fixed-horizon gate; trust/authenticity is external."""
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "entries"}
        or document["schema"] != SCHEMA
        or not isinstance(document["entries"], list)
        or len(document["entries"]) > 1024
    ):
        raise ValueError("Invalid offline qualification catalogue")
    result = []
    identities = set()
    required = {
        "model",
        "artifact",
        "role",
        "specialization",
        "difficulty",
        "scope",
        "qualification_status",
        "case_count",
        "passed",
        "wilson_lower_95",
        "target",
        "suite_sha256",
        "evidence_sha256",
        "runtime",
        "limitations",
        "source_sha256",
        "recorded",
    }
    for row in document["entries"]:
        if (
            not isinstance(row, dict)
            or not required <= set(row)
            or set(row) - required - {"protocol"}
        ):
            raise ValueError("Invalid qualification row")
        if any(not _text(row[k]) for k in ("model", "role", "specialization", "scope", "recorded")):
            raise ValueError("Invalid qualification identity")
        artifact = row["artifact"]
        if (
            not isinstance(artifact, dict)
            or artifact.get("kind") not in {"ollama_manifest", "checkpoint", "declared_runtime"}
            or not _sha(artifact.get("sha256"))
            or (artifact["kind"] == "ollama_manifest" and set(artifact) != {"kind", "sha256"})
            or (
                artifact["kind"] == "checkpoint"
                and (
                    set(artifact) != {"kind", "sha256", "revision"}
                    or not isinstance(artifact.get("revision"), str)
                    or not REVISION.fullmatch(artifact["revision"])
                )
            )
            or (
                artifact["kind"] == "declared_runtime"
                and (
                    set(artifact) != {"kind", "sha256", "revision"}
                    or not _text(artifact.get("revision"))
                    or not isinstance(row["runtime"], dict)
                    or not isinstance(row["runtime"].get("target"), dict)
                    or row["runtime"]["target"].get("revision") != artifact["revision"]
                    or hashlib.sha256(
                        json.dumps(
                            row["runtime"]["target"],
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                            allow_nan=False,
                        ).encode()
                    ).hexdigest()
                    != artifact["sha256"]
                )
            )
            or not _sha(row["suite_sha256"])
            or not _sha(row["evidence_sha256"])
            or not isinstance(row["runtime"], dict)
            or not row["runtime"]
            or not isinstance(row["source_sha256"], dict)
            or not row["source_sha256"]
            or any(not _text(k) or not _sha(v) for k, v in row["source_sha256"].items())
            or not isinstance(row["limitations"], list)
            or not row["limitations"]
            or any(not _text(x) for x in row["limitations"])
        ):
            raise ValueError("Unpinned qualification evidence")
        if row["difficulty"] not in POLICY:
            raise ValueError("Unknown difficulty")
        horizon, target = POLICY[row["difficulty"]]
        p = row["passed"]
        if (
            type(row["case_count"]) is not int
            or row["case_count"] != horizon
            or type(p) is not int
            or not 0 <= p <= horizon
            or type(row["target"]) not in (float, int)
            or row["target"] != target
            or type(row["wilson_lower_95"]) not in (float, int)
            or not math.isfinite(row["wilson_lower_95"])
            or abs(row["wilson_lower_95"] - _wilson(p, horizon)) > 1e-9
            or _wilson(p, horizon) < target
            or row["qualification_status"] != "offline_qualified"
        ):
            raise ValueError("Recorded qualification does not meet its fixed-horizon gate")
        identity = json.dumps(
            [
                row[k]
                for k in ("model", "artifact", "role", "specialization", "difficulty", "runtime")
            ],
            sort_keys=True,
            allow_nan=False,
        )
        if identity in identities:
            raise ValueError("Duplicate qualified configuration")
        identities.add(identity)
        result.append(row)
    return result


def load_catalogue(path: Path | None = None) -> list[dict[str, Any]]:
    target = (
        path
        if path is not None
        else files("potbot.evaluation").joinpath("offline_model_qualifications.json")
    )
    with target.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Offline qualification catalogue exceeds bound")
    return validate_catalogue(json.loads(raw, object_pairs_hook=_unique))


def coverage(rows: Sequence[dict[str, Any]], *, expanded: bool = False) -> dict[str, Any]:
    """Enumerate every specialization/difficulty, including absent deployments.

    A narrow qualification counts as evidence for that cell but never as an
    unrestricted role grant. No availability or routing checks are performed.
    """
    roles = EXPANDED_AUDIT_ROLES if expanded else MODEL_ROLES
    cells = []
    for role in roles:
        for difficulty, (horizon, target) in POLICY.items():
            matches = [
                row for row in rows if row["role"] == role and row["difficulty"] == difficulty
            ]
            qualifications = [
                {
                    "model": row["model"],
                    "artifact": row["artifact"],
                    "specialization": row["specialization"],
                    "scope": row["scope"],
                    "passed": row["passed"],
                    "case_count": row["case_count"],
                    "lower_95": row["wilson_lower_95"],
                    "evidence_sha256": row["evidence_sha256"],
                }
                for row in matches
            ]
            cells.append(
                {
                    "role": role,
                    "difficulty": difficulty,
                    "horizon": horizon,
                    "target": target,
                    "status": "scoped_offline_qualification" if qualifications else "gap",
                    "qualifications": qualifications,
                    "deployment_availability": "not_checked",
                    "live_admission": "separate_required",
                }
            )
    legacy_cells = list(cells)
    if expanded:
        cells.extend(new_scope_cells(POLICY, rows))
    eligible = [c for c in cells if c.get("eligible", True)]
    covered = [c for c in eligible if c["status"] == "scoped_offline_qualification"]
    open_cells = [c for c in eligible if c["status"] != "scoped_offline_qualification"]
    mapped_roles = {c["role"] for c in cells if c["qualifications"]} | set(roles)
    unmapped = [
        {"model": row["model"], "role": row["role"], "difficulty": row["difficulty"]}
        for row in rows
        if row["role"] not in mapped_roles
    ]
    return {
        "cells": cells,
        "cell_count": len(cells),
        "cells_with_scoped_qualification": len(covered),
        "gaps": len(open_cells),
        "gaps_by_difficulty": {
            level: sum(c["difficulty"] == level for c in open_cells) for level in POLICY
        },
        **(
            {
                "eligible_cell_count": len(eligible),
                "excluded_cell_count": len(cells) - len(eligible),
                "excluded_by_status": {
                    status: sum(c["status"] == status for c in cells)
                    for status in ("not_applicable", "unreachable", "draft_not_tiered")
                },
                "legacy_expanded_coverage": {
                    "covered": sum(
                        c["status"] == "scoped_offline_qualification" for c in legacy_cells
                    ),
                    "total": len(legacy_cells),
                },
                "advisory_cells": sum(c["status"] == "advisory_only" for c in eligible),
                "new_scope_eligible_cells": sum(
                    c.get("scope_kind") == "benchmark_scope" for c in eligible
                ),
                "new_scope_strict_qualified_cells": sum(
                    c.get("scope_kind") == "benchmark_scope" for c in covered
                ),
                "new_scope_unqualified_cells": sum(
                    c.get("scope_kind") == "benchmark_scope" for c in open_cells
                ),
                "new_scope_without_advisory_cells": sum(
                    c["status"] == "unqualified" for c in eligible
                ),
                "production_admission_checked": False,
            }
            if expanded
            else {}
        ),
        "unmapped_qualifications": unmapped,
        "note": "Offline evidence of a scoped contract is not a broad role grant.",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot offline-qualifications", description=__doc__)
    parser.add_argument(
        "--catalogue", type=Path, help="Read a separately maintained audit catalogue"
    )
    parser.add_argument(
        "--coverage", action="store_true", help="List all role/difficulty cells and gaps"
    )
    parser.add_argument(
        "--expanded-coverage",
        action="store_true",
        help="List legacy scoped cells plus implemented benchmark scopes, applicability and advisory evidence",
    )
    args = parser.parse_args(argv)
    try:
        rows = load_catalogue(args.catalogue)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "schema": SCHEMA,
                "deployment_availability": "not_checked",
                "live_admission": "separate_required",
                "entries": rows,
                **(
                    {"coverage": coverage(rows, expanded=args.expanded_coverage)}
                    if args.coverage or args.expanded_coverage
                    else {}
                ),
            },
            sort_keys=True,
        )
    )
    return 0
