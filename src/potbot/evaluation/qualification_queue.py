"""Bounded qualification queue for exact candidate/role/difficulty bundles.

This planner emits runnable plans for existing adapter and adjudicator
benchmarks. Advancement regrades journals with inference disabled, never
trusting a cached score summary. Native specialist and stateful qualification
contracts remain separately scoped and cannot be replaced by these probes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.adjudicator_benchmark import (
    AdjudicatorPlan,
    run_adjudicator,
)
from potbot.evaluation.adjudicator_benchmark import main as adjudicator_main
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, _wilson_lower
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.model_adapter_benchmark import (
    AdapterPlan,
    run_adapter,
)
from potbot.evaluation.model_adapter_benchmark import main as adapter_main
from potbot.evaluation.offline_model_qualifications import (
    POLICY,
    load_catalogue,
    validate_catalogue,
)
from potbot.models.prompt_compiler import CompiledPrompt

SCHEMA = "potbot-qualification-queue-v1"
PRIORITY = (
    "extraction",
    "tool_selection",
    "evaluation",
    "adjudication",
    "reasoning",
    "coding",
    "classification",
    "research",
    "planning",
    "steering",
    "synthesis",
)
TIERS = {"micro": 0, "small": 1, "large": 2, "unknown": 3}
Plan = AdapterPlan | AdjudicatorPlan


@dataclass(frozen=True)
class Trial:
    target: ModelTarget
    role: str
    difficulty: str
    io_profile: str = "raw-v1"
    fixture: str = "routing"
    width: int = 3
    join_profile: str = "delimited_v1"
    device: Literal["auto", "cpu"] = "auto"

    def __post_init__(self) -> None:
        if self.role not in MODEL_ROLES or self.difficulty not in POLICY:
            raise InvalidInputError("Unknown qualification queue cell")
        if self.role == "adjudication" and self.fixture != "routing":
            raise InvalidInputError("Adjudicator uses its independent frozen fixture")
        if self.device not in {"auto", "cpu"} or (
            self.device == "cpu" and self.target.backend != "loopback_ollama_v1"
        ):
            raise InvalidInputError("Explicit CPU device requires native Ollama target")
        self.plan("screen")

    def plan(self, split: Literal["screen", "qualification"]) -> Plan:
        if self.role == "adjudication":
            return AdjudicatorPlan(
                self.target, self.difficulty, self.width, self.join_profile, split, self.io_profile
            )
        return AdapterPlan(
            self.target, self.role, self.difficulty, self.io_profile, split, self.fixture
        )

    @property
    def identity(self) -> str:
        # Use the same identity as the screen runner, rejecting redundant aliases.
        identity = self.plan("screen").identity
        return identity if self.device == "auto" else content_hash([identity, self.device])

    @property
    def configuration_id(self) -> str:
        target = asdict(self.target)
        for key in ("id", "tier", "roles"):
            target.pop(key)
        return content_hash(
            {
                "target": target,
                "role": self.role,
                "difficulty": self.difficulty,
                "io_profile": self.io_profile,
                "fixture": self.fixture,
                "device": self.device,
                "join": [self.width, self.join_profile] if self.role == "adjudication" else None,
            }
        )

    @property
    def lane(self) -> str:
        if self.target.backend == "hosted":
            return content_hash(["hosted", self.target.provider])
        url = urlsplit(self.target.base_url or "")
        return content_hash(["loopback", url.hostname, url.port])

    @property
    def command(self) -> str:
        return "adjudicator-benchmark" if self.role == "adjudication" else "model-adapter-benchmark"

    @classmethod
    def from_dict(cls, row: object) -> Trial:
        if (
            not isinstance(row, dict)
            or not {"target", "role", "difficulty"} <= set(row)
            or set(row)
            - {
                "target",
                "role",
                "difficulty",
                "io_profile",
                "fixture",
                "width",
                "join_profile",
                "device",
            }
        ):
            raise InvalidInputError("Malformed qualification queue trial")
        return cls(**{**row, "target": ModelTarget.from_dict(row["target"])})


def load_roster(path: Path) -> tuple[Trial, ...]:
    with path.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise InvalidInputError("Qualification roster exceeds bound")

    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise InvalidInputError("Duplicate qualification roster field")
            result[key] = value
        return result

    document = json.loads(raw, object_pairs_hook=unique)
    if (
        not isinstance(document, dict)
        or set(document) != {"schema", "trials"}
        or document["schema"] != SCHEMA
        or not isinstance(document["trials"], list)
        or not 1 <= len(document["trials"]) <= 256
    ):
        raise InvalidInputError("Invalid qualification roster")
    trials = tuple(Trial.from_dict(row) for row in document["trials"])
    if len({t.configuration_id for t in trials}) != len(trials):
        raise InvalidInputError("Duplicate exact benchmark plans")
    return trials


def _no_inference(_: ModelTarget, __: CompiledPrompt) -> Generation:
    raise StateMismatchError("Qualification queue audit must never dispatch inference")


def _cpu_pin() -> str:
    from potbot.evaluation.agentic_ollama_transport import transport_profile

    return content_hash(transport_profile(cpu_only=True))


def _audit(plan: Plan, folder: Path, expected_pin: str | None = None) -> dict[str, Any] | None:
    if (folder / "active.lock").exists():
        return {"active": True}
    manifest = folder / "manifest.json"
    if not manifest.exists():
        if (folder / "journal.jsonl").exists():
            raise StateMismatchError("Unowned qualification journal")
        return None
    # The runner verifies the complete manifest, exact packet hashes and
    # terminal identities against the plan before reconstructing grades.
    if manifest.stat().st_size > 8 * 1024 * 1024:
        raise StateMismatchError("Qualification manifest exceeds bound")
    document = json.loads(manifest.read_text(encoding="utf-8"))
    pin = document.get("execution_pin")
    if expected_pin is not None and pin != expected_pin:
        raise StateMismatchError("Recorded explicit CPU execution profile differs")
    if isinstance(plan, AdjudicatorPlan):
        return run_adjudicator(
            plan, folder, _no_inference, execution_pin=pin, can_start=lambda: False
        )
    return run_adapter(plan, folder, _no_inference, execution_pin=pin, can_start=lambda: False)


def _write_plan(plan: Plan, path: Path) -> None:
    expected = json.loads(canonical_json(asdict(plan)))
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != expected:
            raise StateMismatchError("Prepared plan changed")
    else:
        save_json(path, expected)


def _record_offline_pass(
    trial: Trial, folder: Path, qual: dict[str, Any], passed: int
) -> dict[str, Any]:
    """Record only a freshly regraded complete independent probe qualification."""
    if qual["held_cases"] or qual["remaining"] or qual["scored"] != qual["horizon"]:
        raise StateMismatchError("Cannot record incomplete qualification")
    qualification = folder / "qualification"
    screen = folder / "screen"
    paths = [
        screen / "manifest.json",
        screen / "journal.jsonl",
        qualification / "manifest.json",
        qualification / "journal.jsonl",
    ]
    if any(not p.is_file() or p.is_symlink() for p in paths):
        raise StateMismatchError("Qualification promotion evidence missing")
    source = {
        p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths
    }
    manifest = json.loads(paths[2].read_text())
    target = json.loads(canonical_json(asdict(trial.target)))
    if trial.target.backend == "loopback_ollama_v1":
        artifact = {
            "kind": "ollama_manifest",
            "sha256": trial.target.revision.removeprefix("sha256:"),
        }
    else:
        # Preserve the exact declared runtime, not a fictitious weight hash.
        artifact = {
            "kind": "declared_runtime",
            "revision": trial.target.revision,
            "sha256": content_hash(target),
        }
    specialization = (
        f"adjudication:{trial.width}-way:{trial.join_profile}"
        if trial.role == "adjudication"
        else f"{trial.role}:{trial.fixture}"
    )
    row = {
        "model": trial.target.model,
        "artifact": artifact,
        "role": trial.role,
        "specialization": specialization,
        "difficulty": trial.difficulty,
        "scope": "independent synthetic probe qualification for the exact recorded contract",
        "qualification_status": "offline_qualified",
        "case_count": qual["horizon"],
        "passed": passed,
        "wilson_lower_95": qual["lower_bound"],
        "target": qual["target"],
        "suite_sha256": manifest["suite_sha256"],
        "evidence_sha256": content_hash(
            {
                "plan": trial.plan("qualification").identity,
                "sources": source,
                "grades": qual["grades"],
            }
        ),
        "runtime": {
            "target": target,
            "device": trial.device,
            "io_profile": trial.io_profile,
            "fixture": trial.fixture,
            "execution_pin": manifest["execution_pin"],
            "width": trial.width if trial.role == "adjudication" else None,
            "join_profile": trial.join_profile if trial.role == "adjudication" else None,
        },
        "limitations": [
            "Qualification is scoped to this frozen benchmark contract, not broad production competence.",
            "Live deployment identity, current grants, safety and resource admission remain separate.",
        ],
        "source_sha256": source,
        "recorded": datetime.fromtimestamp(paths[3].stat().st_mtime, UTC).date().isoformat(),
    }
    doc = {"schema": "potbot-offline-qualification-catalogue-v1", "entries": [row]}
    validate_catalogue(doc)
    receipt = folder / "offline-qualification.json"
    if receipt.exists():
        if json.loads(receipt.read_text()) != doc:
            raise StateMismatchError("Existing offline qualification receipt changed")
    else:
        save_json(receipt, doc)
    return row


def prepare_queue(
    trials: Sequence[Trial],
    root: Path,
    *,
    catalogue: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Emit or advance finite plans, regrading locally; never start inference."""
    if len({t.configuration_id for t in trials}) != len(trials):
        raise InvalidInputError("Duplicate exact trial in queue")
    covered = {(r["role"], r["difficulty"]) for r in catalogue}
    difficulty_order = {name: i for i, name in enumerate(POLICY)}
    ordered = sorted(
        trials,
        key=lambda t: (
            (t.role, t.difficulty) in covered,
            PRIORITY.index(t.role),
            difficulty_order[t.difficulty],
            TIERS[t.target.tier],
            t.target.id,
            t.identity,
        ),
    )
    root.mkdir(parents=True, exist_ok=True)
    entries = []
    offline_passes = []
    for trial in ordered:
        folder = root / trial.identity
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or any(
            (folder / name).is_symlink()
            for name in ("screen", "qualification", "screen.json", "qualification.json")
        ):
            raise InvalidInputError("Qualification queue refuses symlinked trial paths")
        screen_plan = trial.plan("screen")
        screen_dir = folder / "screen"
        screen_file = folder / "screen.json"
        _write_plan(screen_plan, screen_file)
        expected_pin = _cpu_pin() if trial.device == "cpu" else None
        screen = _audit(screen_plan, screen_dir, expected_pin)
        entry = {
            "trial_id": trial.identity,
            "model": trial.target.model,
            "backend": trial.target.backend,
            "device": trial.device,
            "role": trial.role,
            "difficulty": trial.difficulty,
            "io_profile": trial.io_profile,
            "command": trial.command,
            "lane": trial.lane,
            "stage": "screen",
            "status": "pending",
            "plan": str(screen_file),
            "output": str(screen_dir),
            "has_scoped_cell_evidence": (trial.role, trial.difficulty) in covered,
            "live_graph_qualified": False,
        }
        if screen is not None:
            if screen.get("active"):
                entry["status"] = "active_or_unreconciled"
            elif screen["held_cases"]:
                entry["status"] = "held"
            elif screen["remaining"]:
                entry["status"] = "resume"
            else:
                passed = (
                    screen["passed"] if trial.role == "adjudication" else screen["adapted_passed"]
                )
                entry["screen_passed"] = passed
                entry["screen_scored"] = screen["scored"]
                required = math.ceil(screen["horizon"] * POLICY[trial.difficulty][1])
                if screen["scored"] != screen["horizon"] or passed < required:
                    entry["status"] = "screen_below_gate"
                else:
                    qual_plan = trial.plan("qualification")
                    qual_file = folder / "qualification.json"
                    qual_dir = folder / "qualification"
                    _write_plan(qual_plan, qual_file)
                    screen_pin = json.loads((screen_dir / "manifest.json").read_text())[
                        "execution_pin"
                    ]
                    qual_manifest = qual_dir / "manifest.json"
                    if (
                        qual_manifest.exists()
                        and json.loads(qual_manifest.read_text())["execution_pin"] != screen_pin
                    ):
                        raise StateMismatchError(
                            "Qualification execution pin differs from its screen"
                        )
                    entry["screen_execution_pin"] = screen_pin
                    qual = _audit(qual_plan, qual_dir, expected_pin)
                    entry.update(
                        stage="qualification",
                        status="pending",
                        plan=str(qual_file),
                        output=str(qual_dir),
                    )
                    if qual is not None:
                        if qual.get("active"):
                            entry["status"] = "active_or_unreconciled"
                        elif qual["held_cases"]:
                            entry["status"] = "held"
                        else:
                            qp = (
                                qual["passed"]
                                if trial.role == "adjudication"
                                else qual["adapted_passed"]
                            )
                            entry["qualification_scored"] = qual["scored"]
                            entry["qualification_passed"] = qp
                            gate = (
                                "meets_adjudication_probe_target"
                                if trial.role == "adjudication"
                                else "meets_adapter_probe_target"
                            )
                            if qual[gate]:
                                row = _record_offline_pass(trial, folder, qual, qp)
                                offline_passes.append(row)
                                entry["status"] = "scoped_offline_qualified"
                                entry["offline_qualification_receipt"] = str(
                                    folder / "offline-qualification.json"
                                )
                            elif qual["remaining"]:
                                if (
                                    qual["scored"] >= min(24, qual["horizon"])
                                    and _wilson_lower(qp + qual["remaining"], qual["horizon"])
                                    < POLICY[trial.difficulty][1]
                                ):
                                    entry["status"] = "qualification_below_gate"
                                else:
                                    entry["status"] = "resume"
                            else:
                                entry["status"] = "qualification_below_gate"
        entries.append(entry)
    blocked_lanes = {
        e["lane"] for e in entries if e["status"] in ("active_or_unreconciled", "held")
    }
    next_job = next(
        (
            e
            for e in entries
            if e["status"] in ("pending", "resume") and e["lane"] not in blocked_lanes
        ),
        None,
    )
    report = {
        "schema": SCHEMA,
        "roster_sha256": content_hash([asdict(t) for t in trials]),
        "entries": entries,
        "next": next_job,
        "live_promotion": "separate_required",
        "offline_qualifications": offline_passes,
        "unplanned_gaps": [
            {"role": role, "difficulty": difficulty}
            for role in PRIORITY
            for difficulty in POLICY
            if (role, difficulty) not in covered
            and not any((t.role, t.difficulty) == (role, difficulty) for t in trials)
        ],
        "note": "Probe qualification requires the exact workload-specific evidence and deployment gates; native specialists and stateful workflows are not substituted.",
    }
    save_json(root / "queue-report.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot qualification-queue", description=__doc__)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--catalogue", type=Path)
    parser.add_argument("--provider-policy", type=Path)
    parser.add_argument("--run-next", action="store_true")
    parser.add_argument("--confirm-inference", action="store_true")
    parser.add_argument("--max-new-cases", type=int, default=12)
    parser.add_argument("--min-available-ram-mib", type=int, default=8192)
    args = parser.parse_args(argv)
    if (
        args.run_next != args.confirm_inference
        or not 1 <= args.max_new_cases <= 64
        or not 1024 <= args.min_available_ram_mib <= 2**31
    ):
        parser.error("Run one bounded next batch with --run-next --confirm-inference")
    trials = load_roster(args.roster)
    catalogue = load_catalogue(args.catalogue)
    if not args.run_next:
        print(json.dumps(prepare_queue(trials, args.output, catalogue=catalogue), sort_keys=True))
        return 0
    args.output.mkdir(parents=True, exist_ok=True)
    lock = args.output / "queue-active.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise StateMismatchError("Qualification queue already running or unresolved") from exc
    os.close(fd)
    try:
        report = prepare_queue(trials, args.output, catalogue=catalogue)
        print(json.dumps(report, sort_keys=True))
        job = report["next"]
        if job is None:
            return 0
        if job["backend"] != "hosted":
            from potbot.evaluation.routing_resources import spare_ram

            available = spare_ram(args.min_available_ram_mib)
            if available is None or available < 0:
                print(
                    json.dumps({"state": "waiting_for_local_memory", "trial_id": job["trial_id"]})
                )
                return 0
        if job["device"] == "cpu":
            if args.provider_policy:
                parser.error("Local explicit-CPU queue cannot use hosted provider policy")
            from potbot.evaluation.agentic_ollama_transport import (
                generate_ollama,
            )
            from potbot.evaluation.routing_resources import spare_ram

            pin = _cpu_pin()
            if job["stage"] == "qualification" and job["screen_execution_pin"] != pin:
                raise StateMismatchError("Explicit CPU qualification differs from its screen")
            folder = Path(job["output"])
            manifest_path = folder / "manifest.json"
            if (
                manifest_path.exists()
                and json.loads(manifest_path.read_text())["execution_pin"] != pin
            ):
                raise StateMismatchError("Explicit CPU runtime differs from recorded manifest")

            def generate(target: ModelTarget, packet: CompiledPrompt) -> Generation:
                return generate_ollama(target, packet, cpu_only=True)

            def can_start() -> bool:
                free = spare_ram(args.min_available_ram_mib)
                return free is not None and free >= 0

            if job["command"] == "adjudicator-benchmark":
                run_adjudicator(
                    AdjudicatorPlan.load(Path(job["plan"])),
                    folder,
                    generate,
                    max_new_cases=args.max_new_cases,
                    execution_pin=pin,
                    can_start=can_start,
                )
            else:
                run_adapter(
                    AdapterPlan.load(Path(job["plan"])),
                    folder,
                    generate,
                    max_new_cases=args.max_new_cases,
                    execution_pin=pin,
                    can_start=can_start,
                )
            prepare_queue(trials, args.output, catalogue=catalogue)
            return 0
        if job["stage"] == "qualification":
            from potbot.models.hosted_policy import HostedPolicy

            policy_pin = (
                HostedPolicy.read(args.provider_policy).fingerprint
                if args.provider_policy
                else None
            )
            if policy_pin != job["screen_execution_pin"]:
                raise StateMismatchError("Requested qualification policy differs from its screen")
        command = [
            "--plan",
            job["plan"],
            "--output",
            job["output"],
            "--confirm-inference",
            "--max-new-cases",
            str(args.max_new_cases),
        ]
        if args.provider_policy:
            command += ["--provider-policy", str(args.provider_policy)]
        rc = (adjudicator_main if job["command"] == "adjudicator-benchmark" else adapter_main)(
            command
        )
        if rc == 0:
            prepare_queue(trials, args.output, catalogue=catalogue)
        return rc
    finally:
        lock.unlink()
