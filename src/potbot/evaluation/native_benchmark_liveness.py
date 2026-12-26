"""Read-only liveness audit for native, append-only qualification journals.

This verifies recorded request identity and receipt lifecycle, not score quality,
process identity, provider execution, deployment qualification or permission.
A pending or damaged journal is never permission to resend a request.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.offline_model_qualifications import POLICY, _wilson

MAX_INPUT = 32 * 1024 * 1024


class JournalAuditError(ValueError):
    """An input is ambiguous or violates its pinned benchmark contract."""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise JournalAuditError("duplicate JSON object field")
    return result


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise JournalAuditError("benchmark evidence exceeds read limit")
    return data


def _json(raw: bytes) -> Any:
    try:
        return json.loads(
            raw,
            object_pairs_hook=_unique,
            parse_constant=lambda _: (_ for _ in ()).throw(JournalAuditError("nonfinite JSON")),
        )
    except (ValueError, UnicodeError) as exc:
        raise JournalAuditError("invalid benchmark JSON") from exc


def _time(value: Any) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise JournalAuditError("invalid receipt time")
    return float(value)


def _sha(value: Any) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise JournalAuditError("invalid SHA-256 identity")
    return value


def _request(manifest: dict, case: dict) -> dict:
    """Exact wire contract for retained structured-output or native-tool controllers."""
    content = case.get("request", case.get("current_event"))
    options = manifest.get("options", manifest.get("profile"))
    if (
        not isinstance(manifest.get("model"), str)
        or not isinstance(manifest.get("system"), str)
        or not isinstance(content, str)
        or not isinstance(options, dict)
        or type(manifest.get("think")) is not bool
    ):
        raise JournalAuditError("unsupported native request contract")
    if "native_tools" in manifest:
        tools = manifest["native_tools"]
        if (
            "schema" in manifest
            or not isinstance(tools, list)
            or not tools
            or any(
                not isinstance(tool, dict)
                or tool.get("type") != "function"
                or not isinstance(tool.get("function"), dict)
                or not isinstance(tool["function"].get("name"), str)
                or not tool["function"]["name"]
                or not isinstance(tool["function"].get("parameters"), dict)
                for tool in tools
            )
            or len({tool["function"]["name"] for tool in tools}) != len(tools)
        ):
            raise JournalAuditError("unsupported native tool request contract")
        output_contract = {"tools": tools}
    elif isinstance(manifest.get("schema"), dict):
        output_contract = {"format": manifest["schema"]}
    else:
        raise JournalAuditError("unsupported native request contract")
    return {
        "model": manifest["model"],
        "messages": [
            {"role": "system", "content": manifest["system"]},
            {"role": "user", "content": content},
        ],
        "stream": False,
        "think": manifest["think"],
        "keep_alive": "60s",
        **output_contract,
        "options": options,
    }


def _check_simple_score(manifest: dict, case: dict, row: dict) -> bool:
    """Regrade the simple role/decision enum contract; other scorers stay separate."""
    schema = manifest.get("schema", {})
    properties = schema.get("properties", {})
    if not isinstance(properties, dict) or len(properties) != 1:
        return False
    key = next(iter(properties))
    if key not in {"decision", "role"}:
        return False
    prop = properties[key]
    if not isinstance(prop, dict) or not isinstance(prop.get("enum"), list):
        return False
    labels = prop["enum"]
    if (
        not labels
        or not all(isinstance(x, str) for x in labels)
        or case.get("expected") not in labels
    ):
        return False
    if not isinstance(row.get("raw"), str) or not isinstance(row.get("finish"), str):
        raise JournalAuditError("simple typed score lacks observed output or finish")
    actual = None
    try:
        value = _json(row["raw"].encode())
        if (
            isinstance(value, dict)
            and set(value) == {key}
            and type(value[key]) is str
            and value[key] in labels
        ):
            actual = value[key]
    except JournalAuditError:
        pass
    if row.get("actual") != actual and not (actual is None and row.get("actual") == ""):
        raise JournalAuditError("simple typed output differs from recorded label")
    if "valid" in row and row["valid"] is not (actual is not None):
        raise JournalAuditError("simple typed output differs from recorded validity")
    predicted_pass = actual is not None and actual == case["expected"] and row["finish"] == "stop"
    if row["passed"] is not predicted_pass:
        raise JournalAuditError("simple typed output differs from recorded score")
    return True


def _fixed_horizon_feasibility(
    manifest: dict,
    planned: dict,
    dispatched: dict,
    terminal: dict,
    *,
    incomplete_tail: bool,
) -> dict[str, Any] | None:
    """Diagnostic arithmetic only, for an explicitly pinned standard horizon.

    An unresolved dispatch is not retryable and is never counted as an
    available future success. Safety failures and provenance gates remain
    independent even when the mathematical score is still reachable.
    """
    policy = manifest.get("policy")
    if (
        type(policy) is not dict
        or set(policy) != {"screen", "holdout", "minimum"}
        or any(type(n) is not int for n in policy.values())
        or policy["screen"] != 12
    ):
        return None
    horizon = policy["holdout"]
    difficulty = next((d for d, (n, _) in POLICY.items() if n == horizon), None)
    if difficulty is None:
        return None
    target = POLICY[difficulty][1]
    minimum = next(n for n in range(horizon + 1) if _wilson(n, horizon) >= target)
    if policy["minimum"] != minimum:
        return None  # Nonstandard or stale policy; do not infer a gate.
    screen_ids = {i for i, q in planned.items() if q["split"] == "screen"}
    holdout_ids = {i for i, q in planned.items() if q["split"] == "qualification"}
    if len(screen_ids) != 12 or len(holdout_ids) != horizon or len(planned) != 12 + horizon:
        return None
    scored = holdout_ids & terminal.keys()
    passed = sum(terminal[i]["passed"] for i in scored)
    held = (holdout_ids & dispatched.keys()) - terminal.keys()
    remaining = holdout_ids - dispatched.keys()
    # Never treat an incomplete journal tail as resume permission.
    screen_complete = screen_ids <= terminal.keys()
    screen_passed = sum(terminal[i]["passed"] for i in screen_ids & terminal.keys())
    best_without_held = passed + len(remaining)
    needed = max(0, minimum - passed)
    return {
        "difficulty": difficulty,
        "horizon": horizon,
        "minimum_passes": minimum,
        "wilson_target": target,
        "screen_scored": len(screen_ids & terminal.keys()),
        "screen_passed": screen_passed,
        "holdout_scored": len(scored),
        "holdout_passed": passed,
        "held_unresolved": len(held),
        "never_dispatched": len(remaining),
        "passes_needed_without_held": needed,
        "additional_misses_allowed_without_held": max(0, len(remaining) - needed),
        "best_lower_95_without_held": _wilson(best_without_held, horizon),
        "worst_lower_95": _wilson(passed, horizon),
        "mathematically_reachable_without_held": best_without_held >= minimum,
        "screen_all_passed": screen_complete and screen_passed == 12,
        "evidence_ambiguous": bool(dispatched.keys() - terminal.keys()) or incomplete_tail,
        "diagnostic_only": True,
    }


def audit_native_journal(
    directory: Path,
    *,
    now: float,
    deadline_s: float,
    worker_active: bool | None = None,
) -> dict[str, Any]:
    """Observe only committed rows; report a stale report rather than invent a result.

    Read report before journal to tolerate an append occurring concurrently.
    worker_active is supplied by the caller after verifying its owned process,
    not inferred from a PID file or a model name. It is only phase evidence.
    """
    now = _time(now)
    if (
        type(deadline_s) not in (int, float)
        or not math.isfinite(deadline_s)
        or not 0 < deadline_s <= 3600
    ):
        raise JournalAuditError("deadline must be positive and bounded")
    if worker_active is not None and type(worker_active) is not bool:
        raise JournalAuditError("worker_active must be boolean or unknown")
    manifest_raw = _read(directory / "manifest.json")
    manifest_digest = hashlib.sha256(manifest_raw).hexdigest()
    # Older development journals may have no sidecar. A present pin is
    # authoritative, and must match the exact retained manifest bytes.
    try:
        pin = _read(directory / "manifest.sha256").decode("ascii").strip()
    except FileNotFoundError:
        pin = None
    except UnicodeError as exc:
        raise JournalAuditError("invalid manifest pin") from exc
    if pin is not None and _sha(pin) != manifest_digest:
        raise JournalAuditError("manifest pin differs from retained bytes")
    manifest = _json(manifest_raw)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("cases"), list):
        raise JournalAuditError("manifest cases missing")
    artifact = _sha(manifest.get("artifact"))
    planned: dict[str, dict] = {}
    for case in manifest["cases"]:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("id"), str)
            or not 1 <= len(case["id"]) <= 160
        ):
            raise JournalAuditError("invalid case identity")
        if case["id"] in planned or not isinstance(case.get("split"), str):
            raise JournalAuditError("duplicate or invalid planned case")
        if "family" in case and (
            not isinstance(case["family"], str)
            or not 1 <= len(case["family"]) <= 128
            or any(ord(c) < 32 or ord(c) == 127 for c in case["family"])
        ):
            raise JournalAuditError("invalid planned case family")
        planned[case["id"]] = case
    if not planned:
        raise JournalAuditError("empty native manifest")
    if "native_tools" in manifest:
        # Validate the declared transport even while waiting for admission.
        _request(manifest, next(iter(planned.values())))
    report_path = directory / "report.json"
    try:
        report = _json(_read(report_path))
    except FileNotFoundError:
        report = None
    path = directory / "journal.jsonl"
    try:
        raw = _read(path)
    except FileNotFoundError:
        raw = b""
    incomplete_tail = bool(raw and not raw.endswith(b"\n"))
    if incomplete_tail:
        # Last bytes may be from an in-progress append; count no partial row.
        raw = raw[: raw.rfind(b"\n") + 1]
    dispatched: dict[str, dict] = {}
    terminal: dict[str, dict] = {}
    last_dispatch = None
    last_terminal = None
    independently_regraded = 0
    pending: str | None = None
    for line in raw.splitlines():
        row = _json(line)
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("case"), str)
            or row["case"] not in planned
        ):
            raise JournalAuditError("journal row does not belong to manifest")
        case_id = row["case"]
        case = planned[case_id]
        if row.get("split") != case["split"]:
            raise JournalAuditError("journal split differs from manifest")
        if "family" in case and "family" in row and row["family"] != case["family"]:
            raise JournalAuditError("journal family differs from manifest")
        utc = _time(row.get("utc"))
        if utc > now + 5:
            raise JournalAuditError("receipt time is in the future")
        if row.get("phase") == "dispatch":
            if pending is not None or case_id in dispatched:
                raise JournalAuditError("duplicate or overlapping dispatch")
            if last_terminal is not None and utc < last_terminal["utc"]:
                raise JournalAuditError("out-of-order dispatch")
            hashes = [row[k] for k in ("request_sha256", "wire_sha256") if k in row]
            if not hashes or any(
                _sha(value) != content_hash(_request(manifest, case)) for value in hashes
            ):
                raise JournalAuditError("wire identity differs from manifest")
            dispatched[case_id] = row
            last_dispatch = {"case": case_id, "utc": utc}
            pending = case_id
        elif row.get("phase") == "terminal":
            if pending != case_id or case_id not in dispatched or case_id in terminal:
                raise JournalAuditError("terminal has no unique pending dispatch")
            if utc < _time(dispatched[case_id]["utc"]) or type(row.get("passed")) is not bool:
                raise JournalAuditError("invalid terminal receipt")
            if "expected" in case and row.get("expected") != case["expected"]:
                raise JournalAuditError("terminal expected label differs from manifest")
            independently_regraded += int(_check_simple_score(manifest, case, row))
            terminal[case_id] = row
            last_terminal = {"case": case_id, "utc": utc, "passed": row["passed"]}
            pending = None
        else:
            raise JournalAuditError("unknown journal phase")
    split_counts: dict[str, dict[str, int]] = {}
    split_prefix_passes: dict[str, list[int]] = {}
    for row in terminal.values():
        count = split_counts.setdefault(row["split"], {"scored": 0, "passed": 0})
        count["scored"] += 1
        count["passed"] += int(row["passed"])
        prefix = split_prefix_passes.setdefault(row["split"], [0])
        prefix.append(prefix[-1] + int(row["passed"]))
    # The denominator comes from the manifest, never the observed subset.
    # Duration is dispatch-to-terminal wall time, not GPU inference latency.
    coverage: dict[tuple[str, str | None], dict[str, Any]] = {}
    durations: dict[tuple[str, str | None], list[float]] = {}
    for case_id, case in planned.items():
        key = (case["split"], case.get("family"))
        count = coverage.setdefault(
            key,
            {
                "split": key[0],
                "family": key[1],
                "planned": 0,
                "dispatched": 0,
                "scored": 0,
                "passed": 0,
                "in_flight": 0,
                "never_dispatched": 0,
            },
        )
        count["planned"] += 1
        if case_id not in dispatched:
            count["never_dispatched"] += 1
            continue
        count["dispatched"] += 1
        if case_id not in terminal:
            count["in_flight"] += 1
            continue
        row = terminal[case_id]
        count["scored"] += 1
        count["passed"] += int(row["passed"])
        durations.setdefault(key, []).append(_time(row["utc"]) - _time(dispatched[case_id]["utc"]))
    for key, count in coverage.items():
        measured = durations.get(key, [])
        count["receipt_duration_median_s"] = (
            round(statistics.median(measured), 3) if measured else None
        )
        count["receipt_duration_max_s"] = round(max(measured), 3) if measured else None
    report_lag = False
    complete = False
    if report is not None:
        if not isinstance(report, dict) or type(report.get("complete")) is not bool:
            raise JournalAuditError("invalid benchmark report")
        if report.get("manifest_sha256") not in (
            None,
            hashlib.sha256(manifest_raw).hexdigest(),
        ):
            raise JournalAuditError("report manifest identity differs")
        complete = report["complete"]
        results = report.get("results")
        if not isinstance(results, list):
            raise JournalAuditError("unsupported native report")
        seen = set()
        for row in results:
            if not isinstance(row, dict) or not isinstance(row.get("split"), str):
                raise JournalAuditError("invalid report split")
            split = row["split"]
            if split in seen or split not in {q["split"] for q in planned.values()}:
                raise JournalAuditError("duplicate or unknown report split")
            seen.add(split)
            actual = split_counts.get(split, {"scored": 0, "passed": 0})
            for field in ("scored", "passed"):
                recorded = row.get(field)
                if type(recorded) is not int or recorded < 0 or recorded > actual[field]:
                    raise JournalAuditError("report claims score not backed by committed journal")
                report_lag |= recorded < actual[field]
            if row["passed"] > row["scored"]:
                raise JournalAuditError("report passes exceed its scored cases")
            # A lagging report must describe an actual chronological prefix,
            # not just two individually plausible aggregate numbers.
            prefix = split_prefix_passes.get(split, [0])
            if prefix[row["scored"]] != row["passed"]:
                raise JournalAuditError("report score differs from committed prefix")
            if "horizon" in row:
                planned_horizon = sum(case["split"] == split for case in planned.values())
                if type(row["horizon"]) is not int or row["horizon"] != planned_horizon:
                    raise JournalAuditError("report horizon differs from manifest")
        if set(split_counts) - seen:
            report_lag = True
        if complete and (pending is not None or incomplete_tail or report_lag):
            raise JournalAuditError("complete report contradicts journal")
    unresolved = None
    if pending is not None:
        at = _time(dispatched[pending]["utc"])
        age = max(0.0, now - at)
        unresolved = {
            "case": pending,
            "utc": at,
            "age_s": round(age, 3),
            "past_deadline": age > deadline_s,
        }
    if incomplete_tail:
        phase = "journal_tail_incomplete"
    elif unresolved is not None:
        phase = (
            "requires_reconciliation"
            if worker_active is False or unresolved["past_deadline"]
            else "inference_in_flight"
            if worker_active is True
            else "dispatch_unconfirmed"
        )
    elif complete:
        phase = "terminal"
    elif worker_active is True:
        phase = "waiting_between_cases" if dispatched else "waiting_admission"
    elif worker_active is False:
        phase = "stopped_unconfirmed" if dispatched else "not_started"
    else:
        phase = "worker_status_unknown"
    return {
        "manifest_sha256": manifest_digest,
        "manifest_pin_verified": pin is not None,
        "model": manifest.get("model"),
        "artifact": artifact,
        "checked_utc": now,
        "worker_active_observation": worker_active,
        "phase": phase,
        "planned": len(planned),
        "verified_dispatches": len(dispatched),
        "scored": len(terminal),
        "simple_enum_scores_regraded": independently_regraded,
        "passed": sum(row["passed"] for row in terminal.values()),
        "by_split": split_counts,
        "qualification_feasibility": _fixed_horizon_feasibility(
            manifest, planned, dispatched, terminal, incomplete_tail=incomplete_tail
        ),
        "coverage_by_family": sorted(
            coverage.values(), key=lambda count: (count["split"], count["family"] or "")
        ),
        "never_dispatched": len(planned) - len(dispatched),
        "last_dispatch": last_dispatch,
        "last_scored": last_terminal,
        "unresolved": unresolved,
        "report_lag": report_lag,
        "incomplete_tail": incomplete_tail,
        "complete": complete,
        "qualification_verified": False,
        "retry_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--deadline-s", type=float, required=True)
    parser.add_argument("--worker", choices=("active", "inactive", "unknown"), default="unknown")
    parser.add_argument("--now", type=float, default=None)
    args = parser.parse_args()
    status = {"active": True, "inactive": False, "unknown": None}[args.worker]
    try:
        result = audit_native_journal(
            args.directory,
            now=time.time() if args.now is None else args.now,
            deadline_s=args.deadline_s,
            worker_active=status,
        )
    except (JournalAuditError, OSError) as exc:
        print(
            json.dumps(
                {
                    "phase": "evidence_requires_reconciliation",
                    "error": str(exc),
                    "qualification_verified": False,
                    "retry_authorized": False,
                }
            )
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
