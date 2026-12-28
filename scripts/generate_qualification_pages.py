"""Build a public-safe static qualification dashboard from the audited catalogue."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from potbot.domain.model_specialization import MODEL_ROLES
from potbot.evaluation.offline_model_qualifications import POLICY, coverage, load_catalogue

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "src/potbot/evaluation/offline_model_qualifications.json"
ASSETS = Path(__file__).resolve().with_name("qualification_pages_assets")
LEVELS = {"simple": "Easy", "standard": "Medium", "complex": "Difficult"}
OUTPUTS = frozenset({"index.html", "qualification-matrix.json", "dashboard.css", "dashboard.js"})


def label(role: str) -> str:
    return role.replace("_", " ").capitalize()


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def percent(value: float) -> str:
    # Preserve enough decimal places to show why a borderline case qualifies.
    return f"{100 * value:.3f}%"


def public_matrix(catalogue: Path, revision: str) -> dict[str, Any]:
    """Validate the entire catalogue, then deliberately export only audit fields."""
    if re.fullmatch(r"[0-9a-f]{40}", revision) is None:
        raise ValueError("A full lowercase Git commit identity is required")
    records = load_catalogue(catalogue)
    expanded = coverage(records, expanded=True)
    original = coverage(records)
    if expanded["unmapped_qualifications"]:
        raise ValueError("Catalogue has an unmapped qualification role")
    # Preserve every scoped configuration, including multiple models/profiles
    # sharing a cell. coverage() is the sole source of roles, grid and policy.
    cells: list[dict[str, Any]] = []
    for cell in expanded["cells"]:
        qualifications = []
        matching = [
            row
            for row in records
            if row["role"] == cell["role"] and row["difficulty"] == cell["difficulty"]
        ]
        for q, row in zip(cell["qualifications"], matching, strict=True):
            if q["model"] != row["model"] or q["evidence_sha256"] != row["evidence_sha256"]:
                raise ValueError("Catalogue projection changed configuration order")
            profile = row["runtime"].get("io_profile") or row["runtime"].get("profile")
            qualifications.append(
                {
                    **q,
                    "recorded": row["recorded"],
                    "limitations": row["limitations"],
                    "suite_sha256": row["suite_sha256"],
                    "io_profile": profile if isinstance(profile, str) else None,
                    "configuration_sha256": hashlib.sha256(
                        json.dumps(
                            [
                                row["model"],
                                row["artifact"],
                                row["specialization"],
                                row["difficulty"],
                                row["runtime"],
                            ],
                            sort_keys=True,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            allow_nan=False,
                        ).encode("utf-8")
                    ).hexdigest(),
                }
            )
        # Raw runtime metadata, host paths and unreviewed benchmark journals are
        # deliberately not part of the public Pages artifact.
        cells.append(
            {
                "role": cell["role"],
                "role_label": cell.get("role_label")
                or (
                    "Free text synthesis (legacy scoped)"
                    if cell["role"] == "free_text_synthesis"
                    else label(cell["role"])
                ),
                "role_kind": "existing_model_role"
                if cell["role"] in MODEL_ROLES
                else cell.get("scope_kind", "expanded_audit_only"),
                "difficulty": cell["difficulty"],
                "difficulty_label": LEVELS[cell["difficulty"]],
                "horizon": cell["horizon"],
                "target": cell["target"],
                "status": cell["status"],
                "eligible": cell.get("eligible", True),
                **(
                    {
                        k: cell[k]
                        for k in (
                            "suite",
                            "mode",
                            "unit",
                            "scope",
                            "formal_status",
                            "planned_cases",
                            "development_evidence",
                            "production_qualified",
                        )
                    }
                    if cell.get("scope_kind") == "benchmark_scope"
                    else {}
                ),
                "qualifications": qualifications,
                "deployment_availability": "not_checked",
                "live_admission": "separate_required",
            }
        )
    role_count = len({cell["role"] for cell in cells})
    if sum(len(cell["qualifications"]) for cell in cells) != len(records):
        raise ValueError("A scoped record was lost during public projection")
    return {
        "schema": "potbot-qualification-pages/1",
        "source_commit": revision,
        "catalogue_sha256": hashlib.sha256(catalogue.read_bytes()).hexdigest(),
        "recorded_through": max((row["recorded"] for row in records), default=None),
        "role_count": role_count,
        "cell_count": expanded["cell_count"],
        "covered_cells": expanded["cells_with_scoped_qualification"],
        "gaps": expanded["gaps"],
        **{
            key: expanded[key]
            for key in (
                "eligible_cell_count",
                "excluded_cell_count",
                "excluded_by_status",
                "legacy_expanded_coverage",
                "advisory_cells",
                "new_scope_eligible_cells",
                "new_scope_strict_qualified_cells",
                "new_scope_unqualified_cells",
                "new_scope_without_advisory_cells",
                "production_admission_checked",
            )
        },
        "qualified_configurations": len(records),
        "existing_roles_coverage": {
            "covered": original["cells_with_scoped_qualification"],
            "total": original["cell_count"],
        },
        "gaps_by_difficulty": expanded["gaps_by_difficulty"],
        "policy": {
            key: {
                "label": LEVELS[key],
                "case_count": count,
                "wilson_lower_95_target": target,
            }
            for key, (count, target) in POLICY.items()
        },
        "cells": cells,
        "scope_note": (
            "Scoped offline evidence only. Installation, current availability, "
            "permissions, and live model admission remain separate."
        ),
    }


def render_qualification(q: dict[str, Any]) -> str:
    limitations = "".join(f"<li>{esc(item)}</li>" for item in q["limitations"])
    return f"""
      <article class="qualification">
        <div class="model-name">{esc(q["model"])}</div>
        <div class="profile">{esc(q["io_profile"] or q["specialization"])}</div>
        <div class="scoreline">
          <span class="score">{q["passed"]}/{q["case_count"]}</span>
          <span class="bound" title="95% Wilson lower confidence bound">{percent(q["lower_95"])} LB</span>
        </div>
        <details>
          <summary>Scope &amp; evidence</summary>
          <p>{esc(q["specialization"])}</p>
          <p>{esc(q["scope"])}</p>
          <ul class="limitations">{limitations}</ul>
          <dl class="evidence">
            <dt>Recorded</dt><dd>{esc(q["recorded"])}</dd>
            <dt>Configuration SHA-256</dt><dd><code>{esc(q["configuration_sha256"])}</code></dd>
            <dt>Artifact SHA-256</dt><dd><code>{esc(q["artifact"]["sha256"])}</code></dd>
            <dt>Suite SHA-256</dt><dd><code>{esc(q["suite_sha256"])}</code></dd>
            <dt>Evidence SHA-256</dt><dd><code>{esc(q["evidence_sha256"])}</code></dd>
          </dl>
        </details>
      </article>"""


def render_cell(cell: dict[str, Any], revision: str) -> str:
    qualified = bool(cell["qualifications"])
    entries = "".join(render_qualification(q) for q in cell["qualifications"])
    scope_status = cell["status"]
    eligible = cell.get("eligible", True)
    if not qualified and eligible:
        entries = '<p class="gap-text">No qualifying configuration recorded</p>'
    if not eligible:
        entries = f'<p class="gap-text">{esc(scope_status.replace("_", " ").capitalize())}; excluded from eligible coverage.</p>'
    if cell["role_kind"] == "benchmark_scope":
        entries += f'<p class="gap-text">{esc(cell["scope"])}</p>'
        entries += (
            f'<p class="scope-meta"><code>{esc(cell["suite"])}</code> &middot; {esc(cell["mode"])}'
        )
        if cell["unit"] is not None:
            entries += f" &middot; {esc(cell['unit'])}"
        entries += "</p>"
        if eligible:
            entries += f'<p class="scope-meta">Formal evidence: {esc(cell["formal_status"].replace("_", " "))}</p>'
        counts = cell["planned_cases"]
        public_counts = ", ".join(
            f"{k.replace('_', ' ')}: {v}" for k, v in counts.items() if type(v) is int
        )
        if public_counts:
            entries += f'<p class="scope-meta">Planned: {esc(public_counts)}</p>'
        evidence = cell["development_evidence"]
        if evidence:
            path = evidence["source_path"]
            detail = ", ".join(
                f"{k.replace('_', ' ')}: {evidence[k]}"
                for k in (
                    "false_equivalent",
                    "abstained",
                    "needs_review",
                    "invalid_evidence_answers",
                )
                if k in evidence
            )
            entries += (
                f'<p class="scope-meta"><strong>Advisory {evidence["correct"]}/{evidence["scored"]}</strong>'
                f" scored ({evidence['scored']}/{evidence['planned']} planned); {esc(evidence['model'])}."
                f" {esc(evidence['method'])}. {esc(detail)} "
                f'<a href="https://github.com/Synsphere/Potbot/blob/{esc(revision)}/{esc(path)}">Evidence index</a></p>'
            )
    searchable = " ".join(
        [
            cell["role"],
            cell["role_label"],
            cell["difficulty_label"],
            cell.get("scope", ""),
            cell.get("suite", ""),
            (cell.get("development_evidence") or {}).get("model", ""),
        ]
        + [" ".join((q["model"], q["specialization"], q["scope"])) for q in cell["qualifications"]]
    ).lower()
    status = (
        "qualified"
        if qualified
        else "excluded"
        if not eligible
        else "advisory"
        if scope_status == "advisory_only"
        else "gap"
    )
    badge = (
        f"{len(cell['qualifications'])} qualified configuration"
        f"{'s' if len(cell['qualifications']) != 1 else ''}"
        if qualified
        else {
            "excluded": scope_status.replace("_", " "),
            "advisory": "Advisory only",
            "gap": "Unqualified",
        }[status]
    )
    return f"""
      <td class="matrix-cell {status}" data-cell data-difficulty="{esc(cell["difficulty"])}"
          data-status="{status}" data-open="{str(eligible and not qualified).lower()}" data-search="{esc(searchable)}">
        <div class="cell-label">{esc(cell["difficulty_label"])}</div>
        <span class="badge {status}">{esc(badge)}</span>
        {entries}
      </td>"""


def render_html(payload: dict[str, Any]) -> str:
    roles: dict[str, list[dict[str, Any]]] = {}
    for cell in payload["cells"]:
        roles.setdefault(cell["role"], []).append(cell)
    rows = []
    for cells in roles.values():
        role = cells[0]
        kind = (
            "Existing model role"
            if role["role_kind"] == "existing_model_role"
            else "Implemented benchmark scope"
            if role["role_kind"] == "benchmark_scope"
            else "Legacy audit speciality"
        )
        qualified = sum(bool(cell["qualifications"]) for cell in cells)
        eligible_count = sum(cell.get("eligible", True) for cell in cells)
        rows.append(f"""
    <tr data-role-row>
      <th scope="row" class="role-name">
        <span>{esc(role["role_label"])}</span>
        <small>{kind} &middot; {qualified}/{eligible_count} eligible</small>
      </th>
      {"".join(render_cell(cell, payload["source_commit"]) for cell in cells)}
    </tr>""")
    heads = "".join(
        f'<th scope="col" data-difficulty="{key}">{esc(value["label"])}'
        f"<small>{value['case_count']} cases &middot; {percent(value['wilson_lower_95_target'])} LB</small></th>"
        for key, value in payload["policy"].items()
    )
    total = payload["eligible_cell_count"]
    covered = payload["covered_cells"]
    original = payload["existing_roles_coverage"]
    legacy = payload["legacy_expanded_coverage"]
    revision = payload["source_commit"]
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="color-scheme" content="dark light">
  <title>Potbot &middot; Model qualification matrix</title>
  <link rel="stylesheet" href="dashboard.css">
  <script defer src="dashboard.js"></script>
</head>
<body>
  <a class="skip" href="#matrix">Skip to qualification matrix</a>
  <main class="page">
    <header class="hero">
      <p class="eyebrow">POTBOT / BENCHMARK EVIDENCE</p>
      <h1>Model qualification matrix</h1>
      <p class="subtitle">Legacy scoped records and implemented benchmark scopes, with applicability and advisory evidence shown separately.</p>
      <p class="metadata">Source commit <a href="https://github.com/Synsphere/Potbot/commit/{revision}"><code>{revision[:12]}</code></a>
      &middot; Last recorded {esc(payload["recorded_through"] or "none")}</p>
      <div class="hero-actions">
        <a class="button" href="qualification-matrix.json" download>Download matrix JSON</a>
        <a class="source-link" href="https://github.com/Synsphere/Potbot/blob/{revision}/src/potbot/evaluation/offline_model_qualifications.json">Audited source catalogue &#8599;</a>
      </div>
    </header>
    <section class="metrics" aria-label="Qualification totals">
      <div class="metric primary"><span>{covered}/{total}</span><small>Scoped offline passes / eligible cells</small>
        <progress value="{covered}" max="{total}">{covered} of {total}</progress></div>
      <div class="metric"><span>{payload["qualified_configurations"]}</span><small>Scoped configurations</small></div>
      <div class="metric"><span>{payload["role_count"]}</span><small>Identified specialities</small></div>
      <div class="metric missing"><span>{payload["gaps"]}</span><small>Open eligible cells</small></div>
    </section>
    <aside class="boundary"><strong>Offline evidence, not live permission.</strong>
      {esc(payload["scope_note"])} Existing-model-role coverage: {original["covered"]}/{original["total"]}.
      Legacy expanded coverage: {legacy["covered"]}/{legacy["total"]}.
      New benchmark scopes: {payload["new_scope_strict_qualified_cells"]}/{payload["new_scope_eligible_cells"]} strict scoped passes;
      {payload["advisory_cells"]} cells have selected development evidence;
      {payload["excluded_cell_count"]} grid cells are excluded (unreachable, not applicable, or untiered draft).
      No live production admission is asserted.
      The lower bound (LB) is a two-sided 95% Wilson confidence bound, not the raw score.
    </aside>
    <section aria-label="Qualification matrix controls" class="toolbar" id="filters" hidden>
      <label class="search">Find a speciality or model<input id="search" type="search" placeholder="e.g. recovery, Qwen, OCR"></label>
      <label>Coverage<select id="status"><option value="all">All cells</option><option value="qualified">Qualified</option><option value="gap">All open eligible</option><option value="advisory">Advisory only</option><option value="unqualified">No development result / legacy gap</option><option value="excluded">Excluded / draft</option></select></label>
      <label>Difficulty<select id="difficulty"><option value="all">All difficulties</option><option value="simple">Easy</option><option value="standard">Medium</option><option value="complex">Difficult</option></select></label>
      <button id="reset" type="button">Reset filters</button>
      <p id="filter-summary" role="status" aria-live="polite"></p>
    </section>
    <section id="matrix" class="matrix-section" aria-label="All speciality and difficulty qualifications">
      <p class="legend"><span class="badge qualified">Qualified</span> Meets the fixed confidence gate
        <span class="badge gap">Unqualified</span> No scoped passing record
        <span class="badge advisory">Advisory</span> Development evidence only
        <span class="badge excluded">Excluded</span> Not an eligible difficulty cell</p>
      <p id="no-results" hidden>No speciality matches these filters.</p>
      <div class="table-wrap">
        <table>
          <caption class="sr-only">Qualification coverage by speciality and difficulty.</caption>
          <thead><tr><th scope="col">Speciality</th>{heads}</tr></thead>
          <tbody>{"".join(rows)}</tbody>
        </table>
      </div>
    </section>
    <footer>
      Generated from the validated scoped catalogue and separate benchmark-scope inventory by CI. Catalogue SHA-256:
      <code>{payload["catalogue_sha256"]}</code>.
      <a href="https://github.com/Synsphere/Potbot">Potbot on GitHub</a>
    </footer>
  </main>
</body>
</html>
"""


def build(output: Path, catalogue: Path, revision: str) -> dict[str, Any]:
    payload = public_matrix(catalogue, revision)
    output.mkdir(parents=True, exist_ok=True)
    if output.is_symlink() or any(
        p.is_symlink() or p.name not in OUTPUTS for p in output.iterdir()
    ):
        raise ValueError("Output directory contains an unrelated or symlinked artifact")
    (output / "index.html").write_text(render_html(payload), encoding="utf-8", newline="\n")
    (output / "qualification-matrix.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    for name in ("dashboard.css", "dashboard.js"):
        (output / name).write_bytes((ASSETS / name).read_bytes())
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--catalogue", type=Path, default=CATALOGUE)
    args = parser.parse_args(argv)
    result = build(args.output, args.catalogue, args.revision)
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "role_count",
                    "cell_count",
                    "eligible_cell_count",
                    "excluded_cell_count",
                    "advisory_cells",
                    "covered_cells",
                    "gaps",
                    "qualified_configurations",
                    "source_commit",
                    "catalogue_sha256",
                )
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
