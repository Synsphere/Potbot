#!/usr/bin/env python3
"""Freeze bounded benchmark repeats and run the current slot from an external timer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any, BinaryIO
from uuid import NAMESPACE_URL, UUID, uuid5

from potbot.domain.errors import InvalidInputError
from potbot.domain.operation_workbench import operation_id
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import agentic_model_bench, agentic_model_transport
from potbot.models import hosted_policy, prompt_compiler
from potbot.models.envelopes import strict_json
from potbot.models.hosted_policy import HostedPolicy
from scripts import benchmark_agentic_models as benchmark

PROFILE = "potbot.benchmark-repeat-plan/1"
FILES = (
    "suite",
    "models",
    "provider_policy",
    "dataset_card",
    "candidate_package",
    "gold_review",
    "review_bundle",
    "deployment_bindings",
    "experiment_plan",
    "shadow_policy",
)
MAX_PLAN = 32 * 1024
MAX_INPUT = 16 * 1024 * 1024
MAX_SLOTS = 100
BOUNDARY_KEYS = {"start", "interval_minutes", "slots"}
BUDGET_KEYS = {"calls_per_run", "cost_per_run", "calls_total", "cost_total"}
SETTING_KEYS = {"variants", "repeat", "shuffle_seed", "execution_order", "store_text"}


def _bytes(path: Path, limit: int) -> bytes:
    if path.resolve(strict=True) != path.absolute() or not path.is_file():
        raise InvalidInputError("Repeat evidence must be an ordinary local file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise InvalidInputError("Repeat evidence size exceeds its bound")
    return raw


def _write(path: Path, raw: bytes) -> None:
    descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _line(value: object) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(raw: bytes, limit: int) -> dict[str, Any]:
    value = strict_json(raw, max_output_bytes=limit)
    if not isinstance(value, dict):
        raise InvalidInputError("Repeat metadata requires a JSON object")
    return value


def _runtime() -> str:
    # A timer configured before a relevant code update needs a fresh approval.
    paths = (
        Path(__file__),
        Path(benchmark.__file__),
        Path(agentic_model_bench.__file__),
        Path(agentic_model_transport.__file__),
        Path(hosted_policy.__file__),
        Path(prompt_compiler.__file__),
    )
    return content_hash([_digest(path.read_bytes()) for path in paths])


def _host() -> str:
    return content_hash([os.name, platform.node().casefold()])


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise InvalidInputError("Repeat schedules require a timezone-aware start")
    return parsed.astimezone(UTC)


def _configuration(plan: dict[str, Any]) -> datetime:
    window, budget, settings, inputs = (
        plan["window"],
        plan["budget"],
        plan["settings"],
        plan["inputs"],
    )
    if (
        set(window) != BOUNDARY_KEYS
        or set(budget) != BUDGET_KEYS
        or set(settings) != SETTING_KEYS
        or not {"suite", "models"} <= set(inputs) <= set(FILES)
    ):
        raise InvalidInputError("Repeat plan fields differ")
    if (
        type(window["slots"]) is not int
        or not 1 <= window["slots"] <= MAX_SLOTS
        or type(window["interval_minutes"]) is not int
        or not 1 <= window["interval_minutes"] <= 43200
        or type(settings["repeat"]) is not int
        or not 1 <= settings["repeat"] <= 5
        or type(settings["shuffle_seed"]) is not int
        or settings["execution_order"] not in {"shuffled", "model_blocks_v1"}
        or type(settings["store_text"]) is not bool
        or type(plan["allow_paid"]) is not bool
        or type(plan["confirm_prompt_disclosure"]) is not bool
        or any(type(amount) is not int or not 0 <= amount <= 10**12 for amount in budget.values())
        or budget["calls_total"] > 2000
        or window["slots"] * budget["calls_per_run"] > budget["calls_total"]
        or window["slots"] * budget["cost_per_run"] > budget["cost_total"]
    ):
        raise InvalidInputError("Repeat plan exceeds its configured call or cost bounds")
    benchmark._parsed_variants(settings["variants"])
    return _utc(window["start"])


def _matrix(root: Path, plan: dict[str, Any]) -> dict[str, Any]:
    inputs = plan["inputs"]
    for key, digest in inputs.items():
        path = root / "inputs" / f"{key}.json"
        if _digest(_bytes(path, MAX_INPUT)) != digest:
            raise InvalidInputError("Frozen benchmark input changed")
    suite = agentic_model_bench.RoleSuite.from_dict(benchmark._read(root / "inputs/suite.json"))
    models = benchmark._targets(root / "inputs/models.json")
    settings = plan["settings"]
    preflight = benchmark._preflight(
        models, suite, benchmark._parsed_variants(settings["variants"]), settings["repeat"]
    )
    paid = preflight["possible_hosted_calls"]
    if (
        not 1 <= preflight["matrix_attempts"] <= 1600
        or any(model.backend != "deterministic" for model in models)
        and not plan["confirm_prompt_disclosure"]
        or paid
        and (
            not plan["allow_paid"]
            or "provider_policy" not in inputs
            or paid > plan["budget"]["calls_per_run"]
            or not plan["budget"]["cost_per_run"]
        )
    ):
        raise InvalidInputError(
            "Repeat plan needs an admitted matrix and explicit disclosure and spend"
        )
    if paid:
        policy = HostedPolicy.read(root / "inputs/provider_policy.json")
        if not policy.allow_prompt_disclosure:
            raise InvalidInputError("Repeat plan provider policy does not allow prompt disclosure")
    return preflight


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    root = args.directory.absolute()
    if root.resolve() != root or not root.parent.is_dir():
        raise InvalidInputError("Choose a new directory in an existing private local parent")
    raw = {
        key: _bytes(getattr(args, key).resolve(strict=True), MAX_INPUT)
        for key in FILES
        if getattr(args, key) is not None
    }
    project_root = str(args.project_root.resolve(strict=True)) if args.project_root else None
    if ("deployment_bindings" in raw) != (project_root is not None):
        raise InvalidInputError(
            "Freeze the deployment declarations together with their project root"
        )
    if "provider_policy" in raw:
        HostedPolicy.from_dict(json.loads(raw["provider_policy"]))
    plan: dict[str, Any] = {
        "profile": PROFILE,
        "root": str(root),
        "host_sha256": _host(),
        "runner_sha256": _runtime(),
        "window": {
            "start": _utc(args.start).isoformat(),
            "interval_minutes": args.interval_minutes,
            "slots": args.slots,
        },
        "budget": {key: getattr(args, key) for key in sorted(BUDGET_KEYS)},
        "settings": {key: getattr(args, key) for key in sorted(SETTING_KEYS)},
        "inputs": {key: _digest(value) for key, value in raw.items()},
        "project_root": project_root,
        "allow_paid": args.allow_paid,
        "confirm_prompt_disclosure": args.confirm_prompt_disclosure,
    }
    _configuration(plan)
    root.mkdir(mode=0o700)
    (root / "inputs").mkdir(mode=0o700)
    (root / "runs").mkdir(mode=0o700)
    for key, value in raw.items():
        _write(root / "inputs" / f"{key}.json", value)
    plan["matrix"] = _matrix(root, plan)
    encoded = _line(plan)
    digest = _digest(encoded)
    _write(root / "lock", b"1")
    _write(root / "ledger.jsonl", _line({"prepared": digest}))
    _write(root / "repeat-plan.json", encoded)
    return {
        "schedule_sha256": digest,
        "directory": str(root),
        "matrix": plan["matrix"],
        "budget": plan["budget"],
    }


@contextmanager
def _locked(root: Path) -> Iterator[bool]:
    path = root / "lock"
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size != 1:
        raise InvalidInputError("Repeat lock differs")
    with path.open("r+b") as handle:
        try:
            if os.name == "nt":
                msvcrt = import_module("msvcrt")
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            yield False
        except OSError as exc:
            # Windows reports an occupied byte range as EACCES or EDEADLOCK.
            import errno

            if os.name != "nt" or exc.errno not in {errno.EACCES, errno.EDEADLK}:
                raise
            yield False
        else:
            if handle.read(1) != b"1":
                raise InvalidInputError("Repeat lock differs")
            yield True


def _slot_run_id(pin: str, slot: int) -> UUID:
    return uuid5(NAMESPACE_URL, f"potbot.benchmark-repeat/{pin}/{slot}")


def _history(root: Path, pin: str, slots: int) -> tuple[int, int, bool]:
    raw = _bytes(root / "ledger.jsonl", MAX_SLOTS * 1024)
    if not raw.endswith(b"\n"):
        raise InvalidInputError("Repeat ledger ends in a partial receipt")
    rows = [_object(line, 1024) for line in raw.splitlines()]
    if rows[0] != {"prepared": pin} or len(rows) > slots * 2 + 1:
        raise InvalidInputError("Repeat ledger does not belong to this plan")
    last, count, held = -1, 0, False
    for index, entry in enumerate(rows[1:]):
        slot = entry["slot"]
        if type(slot) is not int or not 0 <= slot < slots:
            raise InvalidInputError("Repeat slot receipt is outside the approved window")
        if index % 2 == 0:
            if (
                held
                or slot <= last
                or entry != {"slot": slot, "run_id": str(_slot_run_id(pin, slot))}
            ):
                raise InvalidInputError("Repeat claimed slot differs from its original sequence")
            last, count, held = slot, count + 1, True
        else:
            outcome = entry["status"]
            expected = {"slot": last, "status": outcome, "report_sha256": entry["report_sha256"]}
            if entry != expected or outcome not in {"completed", "held"}:
                raise InvalidInputError("Repeat completion receipt differs")
            if outcome == "completed" or entry["report_sha256"] is not None:
                operation_id(entry["report_sha256"])
            held = outcome == "held"
    return last, count, held


def _append(stream: BinaryIO, value: object) -> None:
    stream.write(_line(value))
    stream.flush()
    os.fsync(stream.fileno())


def _status(budget: dict[str, int], claims: int, **fields: Any) -> dict[str, Any]:
    return {
        **fields,
        "claims": claims,
        "reserved_paid_call_ceiling": claims * budget["calls_per_run"],
        "reserved_cost_ceiling_microunits": claims * budget["cost_per_run"],
    }


def _arguments(root: Path, plan: dict[str, Any]) -> list[str]:
    budget, settings = plan["budget"], plan["settings"]
    argv = [
        "run",
        "--output-dir",
        str(root / "runs"),
        "--max-paid-calls",
        str(budget["calls_per_run"]),
        "--max-cost-microunits",
        str(budget["cost_per_run"]),
        "--variants",
        settings["variants"],
        "--repeat",
        str(settings["repeat"]),
        "--shuffle-seed",
        str(settings["shuffle_seed"]),
        "--execution-order",
        settings["execution_order"],
    ]
    for name in plan["inputs"]:
        argv.extend(("--" + name.replace("_", "-"), str(root / "inputs" / f"{name}.json")))
    if plan["project_root"] is not None:
        argv.extend(("--project-root", plan["project_root"]))
    for name, enabled in (
        ("allow-paid", plan["allow_paid"]),
        ("confirm-prompt-disclosure", plan["confirm_prompt_disclosure"]),
        ("store-text", settings["store_text"]),
    ):
        if enabled:
            argv.append("--" + name)
    return argv


def _outcome(root: Path, plan: dict[str, Any], run: UUID, exit_code: int) -> tuple[str, str | None]:
    path = root / "runs" / str(run) / "report.json"
    if not path.exists():
        return "held", None
    raw = _bytes(path, MAX_INPUT)
    report = json.loads(raw)
    if not isinstance(report, dict) or _line(report) != raw:
        raise InvalidInputError("Repeat report differs from the runner's canonical format")
    matrix, budget = plan["matrix"], plan["budget"]
    if (
        report["run_id"] != str(run)
        or report["suite_sha256"] != matrix["suite_sha256"]
        or report["model_targets_sha256"] != matrix["model_targets_sha256"]
        or not 0 <= report["hosted_attempted_calls"] <= budget["calls_per_run"]
        or not 0 <= report["reserved_ceiling_microunits"] <= budget["cost_per_run"]
    ):
        raise InvalidInputError("Repeat report violates its original plan")
    complete = (
        exit_code == 0
        and report["execution"]["status"] == "completed"
        and len(report["results"]) == matrix["matrix_attempts"]
        and all(row["status"] != "indeterminate" for row in report["results"])
    )
    return "completed" if complete else "held", _digest(raw)


def tick(
    directory: Path,
    expected_pin: str,
    *,
    now: datetime | None = None,
    before_claim: Callable[[dict[str, Any]], bool] | None = None,
    attempt_allowed: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    root = directory.absolute()
    operation_id(expected_pin)
    raw = _bytes(root / "repeat-plan.json", MAX_PLAN)
    if _digest(raw) != expected_pin:
        raise InvalidInputError("Repeat plan hash does not match its approved pin")
    plan = _object(raw, MAX_PLAN)
    if (
        set(plan)
        != {
            "profile",
            "root",
            "host_sha256",
            "runner_sha256",
            "window",
            "budget",
            "settings",
            "inputs",
            "project_root",
            "allow_paid",
            "confirm_prompt_disclosure",
            "matrix",
        }
        or plan["profile"] != PROFILE
        or plan["root"] != str(root)
        or plan["host_sha256"] != _host()
        or plan["runner_sha256"] != _runtime()
    ):
        raise InvalidInputError("Repeat host, location or runner changed")
    start = _configuration(plan)
    slots = plan["window"]["slots"]
    budget = plan["budget"]
    interval = timedelta(minutes=plan["window"]["interval_minutes"])
    with _locked(root) as lock:
        if not lock:
            return {"status": "busy"}
        last, count, held = _history(root, expected_pin, slots)
        observed = now if now is not None else datetime.now(UTC)
        slot = (observed - start) // interval
        if held:
            return _status(budget, count, status="held", slot=last)
        if slot < 0 or slot >= slots:
            return _status(budget, count, status="not_due" if slot < 0 else "expired")
        if slot <= last:
            return _status(
                budget, count, status="already_processed" if slot == last else "missed", slot=slot
            )
        if _matrix(root, plan) != plan["matrix"]:
            raise InvalidInputError("Repeat matrix differs from its original admission")
        runs = root / "runs"
        if runs.resolve(strict=True) != runs or not runs.is_dir():
            raise InvalidInputError("Repeat report directory is unavailable")
        if now is None and (datetime.now(UTC) - start) // interval != slot:
            return _status(budget, count, status="missed", slot=slot)
        if before_claim is not None:
            if not before_claim(plan):
                return _status(budget, count, status="deferred", slot=slot)
            if now is None and (datetime.now(UTC) - start) // interval != slot:
                return _status(budget, count, status="missed", slot=slot)
        run = _slot_run_id(expected_pin, slot)
        with (root / "ledger.jsonl").open("ab") as ledger:
            _append(ledger, {"slot": slot, "run_id": str(run)})
            try:
                result = benchmark.main(
                    _arguments(root, plan),
                    planned_run_id=run,
                    emit_summary=False,
                    attempt_allowed=attempt_allowed,
                )
            except SystemExit:
                result = 2
            status, report = _outcome(root, plan, run, result)
            _append(ledger, {"slot": slot, "status": status, "report_sha256": report})
        return _status(
            budget, count + 1, status=status, slot=slot, run_id=str(run), report_sha256=report
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare", help="freeze a finite, approved repeat plan")
    due = commands.add_parser("tick", help="run at most the current slot")
    for command in (setup, due):
        command.add_argument("--directory", type=Path, required=True)
    due.add_argument("--expected-pin", required=True)
    for name in FILES:
        setup.add_argument(
            "--" + name.replace("_", "-"), type=Path, required=name in {"suite", "models"}
        )
    setup.add_argument("--project-root", type=Path)
    setup.add_argument("--start", required=True)
    setup.add_argument("--interval-minutes", required=True, type=int)
    setup.add_argument("--slots", required=True, type=int)
    for name in sorted(BUDGET_KEYS):
        setup.add_argument("--" + name.replace("_", "-"), type=int, default=0)
    setup.add_argument("--allow-paid", action="store_true")
    setup.add_argument("--confirm-prompt-disclosure", action="store_true")
    setup.add_argument("--store-text", action="store_true")
    setup.add_argument("--repeat", type=int, default=1)
    setup.add_argument("--variants", default="generic,family,model_role")
    setup.add_argument("--shuffle-seed", type=int, default=42)
    setup.add_argument(
        "--execution-order", choices=("shuffled", "model_blocks_v1"), default="shuffled"
    )
    args = parser.parse_args(argv)
    try:
        result = (
            prepare(args) if args.command == "prepare" else tick(args.directory, args.expected_pin)
        )
    except (InvalidInputError, ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        from potbot.domain.errors import DomainError

        # Paths, case contents and provider details must stay out of scheduler output.
        if isinstance(exc, DomainError):
            parser.exit(2, exc.message + "\n")
        parser.exit(2, "Repeat plan or retained evidence could not be read.\n")
    print(json.dumps(result, sort_keys=True))
    return 2 if result.get("status") == "held" else 0


if __name__ == "__main__":
    raise SystemExit(main())
