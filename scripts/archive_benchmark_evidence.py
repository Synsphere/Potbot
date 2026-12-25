#!/usr/bin/env python3
"""Archive recorded benchmark scores and configuration without raw prompt/response bodies.

Source is explicitly supplied, and never written. Retain the source-file digest and
record order; projected evidence is not a fresh qualification or deduplicated score.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = "potbot.benchmark-evidence-snapshot/1"
SOURCE_NAMES = frozenset(
    """
manifest.json journal.jsonl report.json screen.json plan.json safety.json summary.json
results.jsonl boundary.json dispatch.jsonl progress.json events.jsonl qualification.json
failed.json holdout-summary.json execution-settings.json queue-report.json
offline-qualification.json queue.jsonl paired-source-manifest.json hard-summary.json
download-receipt.json audit.json screen-summary.json queue.json combined-results.jsonl
request-metrics.jsonl finished.json suite.json benchmark-horde.jsonl status.json
scenario-results.jsonl combined-summary.json status.jsonl gptoss-combined-results.jsonl
roster.json receipt.json preflight-rejected-execution-settings.json verified-tag.json
screen-journal.jsonl screen-manifest.json training.json nemotron-case-manifest.json
paired-case-manifest.json paired-summary.json exclusions.json evidence.json
Gemma-E4B-Offline-Qualification.json
""".split()
)
EXTRA_ROOTS = ("offline-qualification-gemma-e4b", "qualification-gap-queue-20261223")
EXTRA_TOP = re.compile(
    r"^(?:coverage-cycle-|hard-(?:coding|reasoning)-regrade-|Dragon-Potbot-Qualification-Roster"
    r"|simple-local-preference|run[0-9]+-)[A-Za-z0-9_.-]*\.(?:json|jsonl)$"
)
SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,159}$")
SAFE_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:/+-]{0,159}$")
PRIVATE = re.compile(
    r"(?:password|secret|credential|api.?key|access.?token|auth.?token|bearer|cookie|authorization)",
    re.I,
)
OPAQUE_SECRET = re.compile(r"^(?:sk-|gh[pousr]_|hf_|xox[baprs]-|AKIA|ASIA)", re.I)
CONTENT = frozenset(
    """
raw system user prompt messages content text answer response_body input output candidate
candidates normalized rationale reasoning_text thinking_text observed_response
documentation url base_url endpoint path cwd command command_line stderr stdout
""".split()
)
LABEL_FIELDS = frozenset(
    """
id case case_id intent_id category family role specialization difficulty level split
phase status outcome event finish done_reason model requested_model model_reported models
name artifact digest sha256 identity revision profile io_profile join_profile fixture suite
schema mode runner backend device tier format scope code class error_type safe_reason
load_mode manifest cell_key selected expected actual result reason kind type stage track
family_id plan_sha256 request_sha256 prompt_sha256 case_sha256 case_source_digest
source_cases_sha256 suite_sha256 evidence_sha256 execution_pin source_manifest_sha256
hard_source_sha holdout_sha first_new_index planned_case_ids cases order flags
timestamp utc recorded model_manifest source_sha256 observed runner_name manifest_before_and_residency_after
""".split()
)


# These maps have role/model names as keys and numeric metrics as values.
# Unknown strings are always committed as hashes, not reproduced.
def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def withheld(value: Any) -> dict[str, Any]:
    raw = canonical(value)
    return {"_withheld_sha256": digest(raw), "_bytes": len(raw)}


def safe_label(value: str) -> bool:
    return bool(SAFE_LABEL.fullmatch(value)) and not (
        PRIVATE.search(value)
        or OPAQUE_SECRET.search(value)
        or "://" in value
        or re.match(r"^[A-Za-z]:[/\\]", value)
        or value.startswith(("/", "\\"))
    )


def project(value: Any, key: str = "") -> Any:
    """Retain structured metrics, safe identifiers, and evidence hashes."""
    if PRIVATE.search(key) or key.lower() in CONTENT:
        return withheld(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if re.fullmatch(r"(?:sha256:)?[a-fA-F0-9]{64}", value):
            return value
        if key in LABEL_FIELDS and safe_label(value):
            return value
        return withheld(value)
    if isinstance(value, list):
        return [project(item, key) for item in value]
    if isinstance(value, dict):
        out = {}
        for k, item in value.items():
            safe = (
                bool(SAFE_KEY.fullmatch(k))
                and not PRIVATE.search(k)
                and not OPAQUE_SECRET.search(k)
                and "://" not in k
                and not re.match(r"^[A-Za-z]:[/\\]", k)
            )
            dest = k if safe else "_key_sha256_" + digest(k.encode())
            out[dest] = project(item, k)
        return out
    raise TypeError(type(value).__name__)


def source_paths(root: Path) -> list[Path]:
    """Restrict collection to benchmark run directories and known evidence roots."""
    paths: set[Path] = set()
    for entry in root.iterdir():
        if entry.is_symlink():
            continue
        if entry.is_file() and EXTRA_TOP.fullmatch(entry.name):
            paths.add(entry)
        if entry.is_dir() and (re.match(r"^run[0-9]", entry.name) or entry.name in EXTRA_ROOTS):
            for file in entry.rglob("*"):
                if not file.is_file() or file.is_symlink():
                    continue
                if file.name not in SOURCE_NAMES and not re.fullmatch(
                    r"[A-Za-z0-9_.-]+-settings\.json", file.name
                ):
                    continue
                # Path aliases are never followed outside the requested source.
                if file.resolve().is_relative_to(root.resolve()):
                    paths.add(file)
    return sorted(paths, key=lambda p: p.relative_to(root).as_posix())


def snapshot_source(root: Path, file: Path) -> dict[str, Any]:
    relative = file.relative_to(root).as_posix()
    if not all(safe_label(part) for part in Path(relative).parts):
        relative = "withheld-source-" + digest(relative.encode())
    # A single byte snapshot taken from each source. A growing journal may
    # contain a trailing incomplete line, which is retained only by its digest.
    raw = file.read_bytes()
    records = []
    errors = 0
    if file.suffix == ".jsonl":
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                records.append(project(json.loads(line.decode("utf-8-sig"))))
            except (ValueError, UnicodeError):
                errors += 1
                records.append({"_unparsed_sha256": digest(line), "_bytes": len(line)})
    else:
        try:
            decoded = json.loads(raw)
            records = (
                [project(x) for x in decoded] if isinstance(decoded, list) else [project(decoded)]
            )
        except (ValueError, UnicodeError):
            errors += 1
            records = [{"_unparsed_sha256": digest(raw), "_bytes": len(raw)}]
    return {
        "source": relative,
        "source_sha256": digest(raw),
        "source_bytes": len(raw),
        "record_count": len(records),
        "unparsed_records": errors,
        "records": records,
    }


def archive(root: Path, destination: Path, as_of: str) -> dict[str, Any]:
    root = root.resolve()
    destination = destination.resolve()
    if destination.is_relative_to(root):
        # An isolated repository may sit inside the benchmark workspace;
        # it must not be one of the scanned benchmark run roots.
        relative = destination.relative_to(root)
        if relative.parts and (
            relative.parts[0].startswith("run") or relative.parts[0] in EXTRA_ROOTS
        ):
            raise ValueError("Destination overlaps benchmark source")
    paths = source_paths(root)
    if not paths:
        raise ValueError("No benchmark evidence sources found")
    destination.mkdir(parents=True, exist_ok=True)
    data = destination / "results.jsonl.gz"
    by_run: dict[str, Counter[str]] = {}
    kinds: Counter[str] = Counter()
    count = errors = total_bytes = 0
    with (
        data.open("wb") as output,
        gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as compressed,
    ):
        for file in paths:
            row = snapshot_source(root, file)
            compressed.write(canonical(row) + b"\n")
            run = row["source"].split("/", 1)[0]
            c = by_run.setdefault(run, Counter())
            c["source_files"] += 1
            c["records"] += row["record_count"]
            c["unparsed_records"] += row["unparsed_records"]
            c["source_bytes"] += row["source_bytes"]
            kinds[file.name] += 1
            count += row["record_count"]
            errors += row["unparsed_records"]
            total_bytes += row["source_bytes"]
    index = destination / "run-index.csv"
    fields = ["source_group", "source_files", "records", "unparsed_records", "source_bytes"]
    with index.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for run, counts in sorted(by_run.items()):
            writer.writerow(dict(source_group=run, **counts))
    summary = {
        "schema": SCHEMA,
        "as_of_utc": as_of,
        "source_groups": len(by_run),
        "benchmark_run_directories": sum(
            k.startswith("run") and "/" not in k and not k.endswith(".jsonl") for k in by_run
        ),
        "source_files": len(paths),
        "source_records": count,
        "unparsed_records": errors,
        "source_bytes": total_bytes,
        "source_files_by_name": dict(kinds),
        "results_sha256": digest(data.read_bytes()),
        "run_index_sha256": digest(index.read_bytes()),
        "qualification_authority": "none",
        "note": "Non-deduplicated source records; reports and journals may repeat results. Content strings withheld.",
    }
    (destination / "snapshot.json").write_bytes(canonical(summary) + b"\n")
    return summary


def verify(destination: Path) -> dict[str, Any]:
    summary = json.loads((destination / "snapshot.json").read_bytes())
    if summary["schema"] != SCHEMA or summary["qualification_authority"] != "none":
        raise ValueError("Invalid snapshot schema/authority")
    data = destination / "results.jsonl.gz"
    index = destination / "run-index.csv"
    if (
        digest(data.read_bytes()) != summary["results_sha256"]
        or digest(index.read_bytes()) != summary["run_index_sha256"]
    ):
        raise ValueError("Archive digest mismatch")
    seen: set[str] = set()
    totals: Counter[str] = Counter()
    groups: dict[str, Counter[str]] = {}
    with gzip.open(data, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            name = row["source"]
            if name in seen or row["record_count"] != len(row["records"]):
                raise ValueError("Duplicate source or record count mismatch")
            if not re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"]):
                raise ValueError("Invalid source digest")
            seen.add(name)
            group = groups.setdefault(name.split("/", 1)[0], Counter())
            for key, val in (
                ("source_files", 1),
                ("records", row["record_count"]),
                ("unparsed_records", row["unparsed_records"]),
                ("source_bytes", row["source_bytes"]),
            ):
                group[key] += val
                totals[key] += val
    if (
        totals["source_files"],
        totals["records"],
        totals["unparsed_records"],
        totals["source_bytes"],
    ) != (
        summary["source_files"],
        summary["source_records"],
        summary["unparsed_records"],
        summary["source_bytes"],
    ) or len(groups) != summary["source_groups"]:
        raise ValueError("Archive totals mismatch")
    with index.open(encoding="utf-8", newline="") as source:
        indexed = {
            row.pop("source_group"): Counter({k: int(v) for k, v in row.items()})
            for row in csv.DictReader(source)
        }
    if indexed != groups:
        raise ValueError("Run index mismatch")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if args.verify:
        summary = verify(args.destination)
    else:
        if args.source is None:
            parser.error("--source is required when creating a snapshot")
        summary = archive(
            args.source, args.destination, args.as_of or datetime.now(UTC).isoformat()
        )
        verify(args.destination)
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
