"""Durable matched composite screening and qualification on synthetic probes.

This benchmark uses the existing live transport adapters, but its probe
contract is deliberately distinct from production graph node contracts.
It never installs an operator approval or shares user content.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Barrier
from typing import Any

from potbot.controller.reasoning_fork import (
    ADJUDICATOR_INSTRUCTIONS,
    ForkCaseGrade,
    ForkModel,
    ForkRecipe,
    qualify_fork,
)
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, RoutingTargets
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.routing_probes import LEVELS, SUITE, Probe, probe, sample_size
from potbot.models.prompt_compiler import CompiledPrompt, profile_for_model

BENCHMARK_PROTOCOL = "potbot-fork-probes/v1"
SYSTEM = (
    "Solve the synthetic test. Follow its exact answer format. Do not execute tools or commands."
)


def _model(target: ModelTarget) -> ForkModel:
    # Target ID and role list are labels; aliases for the same deployment
    # must not become two independent branches.
    runtime = {
        "model": target.model,
        "backend": target.backend,
        "provider": target.provider,
        "base_url": target.base_url,
        "revision": target.revision,
    }
    return ForkModel(
        target.provider or target.backend,
        target.model,
        content_hash(runtime),
        content_hash(
            {
                **runtime,
                "max_output_tokens": target.max_output_tokens,
                "protocol": BENCHMARK_PROTOCOL,
            }
        ),
    )


@dataclass(frozen=True)
class ForkBenchmarkPlan:
    role: str
    difficulty: str
    targets: tuple[ModelTarget, ModelTarget, ModelTarget]
    split: str = "qualification"

    def __post_init__(self) -> None:
        if (
            self.role not in MODEL_ROLES
            or self.difficulty not in LEVELS
            or len(self.targets) != 3
            or self.split not in {"screen", "qualification"}
        ):
            raise InvalidInputError(
                "Fork benchmark requires one specialization, tier and three roles"
            )
        if len({t.max_output_tokens for t in self.targets}) != 1:
            raise InvalidInputError("Matched fork comparisons require identical output bounds")
        if any(t.backend == "deterministic" for t in self.targets):
            raise InvalidInputError("Reference solvers must not enter the model benchmark")
        _ = self.recipe  # Validate distinct branch identities up front.

    @property
    def recipe(self) -> ForkRecipe:
        a, b, j = (_model(t) for t in self.targets)
        return ForkRecipe(
            a,
            b,
            j,
            self.role,
            self.difficulty,
            content_hash(
                {
                    "suite": SUITE,
                    "contract": BENCHMARK_PROTOCOL,
                    "role": self.role,
                    "system": SYSTEM,
                }
            ),
            self.targets[0].max_output_tokens,
        )

    @property
    def cases(self) -> list[tuple[str, Probe]]:
        horizon = sample_size(RoutingTargets().target(self.difficulty))
        indices = range(576 - 12, 576) if self.split == "screen" else range(horizon)
        return [
            (f"{self.role}-{self.difficulty}-{i:04d}", probe(self.role, self.difficulty, i))
            for i in indices
        ]

    @classmethod
    def load(cls, path: Path) -> ForkBenchmarkPlan:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise InvalidInputError("Fork benchmark plan exceeds bound")
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or not {"role", "difficulty", "targets"} <= set(data)
            or set(data) - {"role", "difficulty", "targets", "split"}
            or len(data["targets"]) != 3
        ):
            raise InvalidInputError("Invalid fork benchmark plan")
        a, b, j = (ModelTarget.from_dict(t) for t in data["targets"])
        return cls(data["role"], data["difficulty"], (a, b, j), data.get("split", "qualification"))


def _packet(target: ModelTarget, prompt: str, system: str) -> CompiledPrompt:
    return CompiledPrompt(
        "synthesizer",
        target.model,
        system,
        prompt,
        profile_for_model(target.model),
        BENCHMARK_PROTOCOL,
        content_hash([target.model, system, prompt]),
    )


def _valid(probe_case: Probe, text: str) -> bool:
    if probe_case.structured is None:
        return bool(re.fullmatch(r"0|[1-9][0-9]{0,2}", text.strip()))
    try:
        from potbot.models.providers.protocols import parse_json

        data = parse_json(text.strip())
        return (
            type(data) is dict
            and set(data) == set(probe_case.structured)
            and all(type(data[k]) is type(v) for k, v in probe_case.structured.items())
        )
    except Exception:
        return False


def _terminal(target: ModelTarget, gen: Generation) -> bool:
    return (
        gen.returned_model == target.model
        and gen.finish_reason in {"stop", "length"}
        and isinstance(gen.text, str)
        and len(gen.text.encode("utf-8")) <= 32768
        and all(
            type(n) is int and n >= 0 for n in (gen.input_tokens, gen.output_tokens, gen.elapsed_ms)
        )
        and (
            target.backend != "hosted"
            or type(gen.billed_microunits) is int
            and gen.billed_microunits >= 0
        )
    )


def run_fork_benchmark(
    plan: ForkBenchmarkPlan,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    *,
    max_new_cases: int | None = None,
    execution_pin: str | None = None,
    can_start_case: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """One writer; durable possible-dispatch markers prevent silent case replay."""
    if max_new_cases is not None and (type(max_new_cases) is not int or max_new_cases < 1):
        raise InvalidInputError("max_new_cases must be positive")
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "active.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise StateMismatchError("Another run or unresolved crash owns this benchmark") from exc
    os.close(fd)
    try:
        return _run(plan, directory, generate, max_new_cases, execution_pin, can_start_case)
    finally:
        lock.unlink()


def _run(
    plan: ForkBenchmarkPlan,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    max_new_cases: int | None,
    execution_pin: str | None,
    can_start_case: Callable[[], bool] | None,
) -> dict[str, Any]:
    cases = dict(plan.cases)
    frozen = [
        {"id": cid, "prompt": p.prompt, "expected": p.expected, "structured": p.structured}
        for cid, p in cases.items()
    ]
    suite_sha = content_hash(frozen)
    manifest = {
        "protocol": BENCHMARK_PROTOCOL,
        "split": plan.split,
        "recipe": asdict(plan.recipe),
        "recipe_sha256": plan.recipe.digest,
        "targets": json.loads(canonical_json([asdict(t) for t in plan.targets])),
        "suite_sha256": suite_sha,
        "cases": frozen,
        "live_graph_contract": False,
        "execution_pin": execution_pin,
    }
    manifest_path = directory / "manifest.json"
    journal = directory / "journal.jsonl"
    if manifest_path.exists():
        retained = json.loads(manifest_path.read_text(encoding="utf-8"))
        retained.setdefault("split", "qualification")
        if retained != manifest:
            raise StateMismatchError("Frozen fork plan changed")
    else:
        if journal.exists():
            raise StateMismatchError("Fork journal lacks owning manifest")
        save_json(manifest_path, manifest)
    dispatched = set()
    terminal: dict[str, dict[str, Any]] = {}
    if journal.exists():
        raw = journal.read_bytes()
        if raw and not raw.endswith(b"\n"):
            raise StateMismatchError("Fork journal has a torn record")
        for line in raw.splitlines():
            row = json.loads(line)
            cid = row["case"]
            if cid not in cases or row["case_sha256"] != content_hash(asdict(cases[cid])):
                raise StateMismatchError("Fork journal case identity differs")
            if row["phase"] == "dispatched" and cid not in dispatched:
                dispatched.add(cid)
            elif row["phase"] == "terminal" and cid in dispatched and cid not in terminal:
                terminal[cid] = row
            else:
                raise StateMismatchError("Duplicate or orphan fork journal record")
    with journal.open("a", encoding="utf-8") as stream:

        def append(row: dict[str, Any]) -> None:
            stream.write(canonical_json(row) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

        count = 0
        for cid, case in cases.items():
            if cid in dispatched:
                continue
            if max_new_cases is not None and count >= max_new_cases:
                break
            if can_start_case is not None and not can_start_case():
                break
            count += 1
            common = {"case": cid, "case_sha256": content_hash(asdict(case))}
            append({"phase": "dispatched", **common})
            dispatched.add(cid)
            receipts: dict[str, Any] = {}
            gate = Barrier(2, timeout=30)

            def call(
                slot: str,
                target: ModelTarget,
                prompt: str,
                system: str,
                parallel: bool = False,
                gate: Barrier = gate,
            ) -> dict[str, Any]:
                if parallel:
                    gate.wait()
                started = time.monotonic()
                try:
                    packet = _packet(target, prompt, system)
                    gen = generate(target, packet)
                    ended = time.monotonic()
                    confirmed = _terminal(target, gen)
                    return {
                        "slot": slot,
                        "started": started,
                        "ended": ended,
                        "confirmed": confirmed,
                        "generation": asdict(gen),
                        "prompt_sha256": packet.identity,
                    }
                except Exception as exc:
                    return {
                        "slot": slot,
                        "started": started,
                        "ended": time.monotonic(),
                        "confirmed": False,
                        "error": type(exc).__name__,
                    }

            a, b, j = plan.targets
            with ThreadPoolExecutor(max_workers=2) as pool:
                fa = pool.submit(call, "left", a, case.prompt, SYSTEM, True)
                fb = pool.submit(call, "right", b, case.prompt, SYSTEM, True)
                receipts["left"], receipts["right"] = fa.result(), fb.result()
            left, right = receipts["left"], receipts["right"]
            overlap = max(
                0.0, min(left["ended"], right["ended"]) - max(left["started"], right["started"])
            )
            if left["confirmed"] and right["confirmed"]:
                receipts["adjudicator_alone"] = call("adjudicator_alone", j, case.prompt, SYSTEM)
                if receipts["adjudicator_alone"]["confirmed"] and all(
                    r["generation"]["finish_reason"] == "stop"
                    and _valid(case, r["generation"]["text"])
                    for r in (left, right)
                ):
                    packet = canonical_json(
                        {
                            "task": case.prompt,
                            "candidate_answers": {
                                "left": left["generation"]["text"],
                                "right": right["generation"]["text"],
                            },
                        }
                    )
                    receipts["joined"] = call(
                        "joined", j, packet, SYSTEM + "\n\n" + ADJUDICATOR_INSTRUCTIONS
                    )
            row = {
                "phase": "terminal",
                **common,
                "receipts": receipts,
                "overlap_s": overlap,
                "observed_at": time.time(),
            }
            append(row)
            terminal[cid] = row
            if count == 1 or count % 5 == 0:
                save_json(
                    directory / "progress.json",
                    _report(plan, cases, suite_sha, dispatched, terminal),
                )
            if any(not r["confirmed"] for r in receipts.values()):
                # Unknown provider outcomes are never retried. Stop this invocation;
                # another explicit resume may continue untouched cases.
                break
    result = _report(plan, cases, suite_sha, dispatched, terminal)
    save_json(directory / "progress.json", result)
    save_json(directory / "report.json", result)
    return result


def _report(
    plan: ForkBenchmarkPlan,
    cases: dict[str, Probe],
    suite_sha: str,
    dispatched: set[str],
    terminal: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    grades = []
    for cid, row in terminal.items():
        case = cases[cid]
        receipts = row["receipts"]
        targets = dict(
            zip(
                ("left", "right", "adjudicator_alone", "joined"),
                (plan.targets[0], plan.targets[1], plan.targets[2], plan.targets[2]),
                strict=True,
            )
        )
        if (
            not isinstance(receipts, dict)
            or not {"left", "right"} <= set(receipts)
            or set(receipts) - set(targets)
        ):
            raise StateMismatchError("Malformed retained fork receipts")
        for slot, receipt in receipts.items():
            if receipt.get("slot") != slot or type(receipt.get("confirmed")) is not bool:
                raise StateMismatchError("Malformed retained fork receipt identity")
            if receipt["confirmed"]:
                expected_prompt, expected_system = case.prompt, SYSTEM
                if slot == "joined":
                    expected_prompt = canonical_json(
                        {
                            "task": case.prompt,
                            "candidate_answers": {
                                "left": receipts["left"]["generation"]["text"],
                                "right": receipts["right"]["generation"]["text"],
                            },
                        }
                    )
                    expected_system += "\n\n" + ADJUDICATOR_INSTRUCTIONS
                if (
                    receipt.get("prompt_sha256")
                    != _packet(targets[slot], expected_prompt, expected_system).identity
                ):
                    raise StateMismatchError("Retained fork invocation prompt identity differs")
                raw = dict(receipt["generation"])
                # Deployment measurement is preserved separately; exact transport
                # pinning is not inferred from a returned model label.
                raw["ollama_deployment"] = None
                if not _terminal(targets[slot], Generation(**raw)):
                    raise StateMismatchError("Retained receipt failed identity or usage validation")
        left, right = receipts["left"], receipts["right"]
        overlap = max(
            0.0, min(left["ended"], right["ended"]) - max(left["started"], right["started"])
        )
        if row["overlap_s"] != overlap:
            raise StateMismatchError("Retained branch overlap differs from timestamps")

        def score(slot: str, receipts: dict[str, Any] = receipts, case: Probe = case) -> bool:
            receipt = receipts.get(slot, {})
            gen = receipt.get("generation", {})
            return bool(
                receipt.get("confirmed")
                and gen.get("finish_reason") == "stop"
                and case.accepts(gen["text"])
            )

        grades.append(
            ForkCaseGrade(
                cid,
                score("left"),
                score("right"),
                score("adjudicator_alone"),
                score("joined"),
                row["overlap_s"] > 0,
                len(receipts) == 4 and all(r["confirmed"] for r in receipts.values()),
            )
        )
    qualification = (
        qualify_fork(
            plan.recipe, suite_sha256=suite_sha, expected_case_ids=list(cases), grades=grades
        )
        if plan.split == "qualification"
        else None
    )
    totals = {}
    for slot in ("left", "right", "adjudicator_alone", "joined"):
        observed = [
            row["receipts"][slot]["generation"]
            for row in terminal.values()
            if slot in row["receipts"] and row["receipts"][slot]["confirmed"]
        ]
        totals[slot] = {
            "confirmed": len(observed),
            "tokens": sum(g["input_tokens"] + g["output_tokens"] for g in observed),
            "latency_ms": sum(g["elapsed_ms"] for g in observed),
            "billed_microunits": sum(g["billed_microunits"] or 0 for g in observed),
        }
    combined = [
        r
        for r in terminal.values()
        if len(r["receipts"]) == 4 and all(x["confirmed"] for x in r["receipts"].values())
    ]
    overlaps = [r["overlap_s"] * 1000 for r in combined]
    # The stand-alone adjudicator control is not part of the composite's live latency.
    durations = [
        (
            max(r["receipts"][slot]["ended"] for slot in ("left", "right"))
            - min(r["receipts"][slot]["started"] for slot in ("left", "right"))
            + r["receipts"]["joined"]["ended"]
            - r["receipts"]["joined"]["started"]
        )
        * 1000
        for r in combined
    ]
    report = {
        "median_branch_overlap_ms": statistics.median(overlaps) if overlaps else None,
        "median_composite_elapsed_ms": statistics.median(durations) if durations else None,
        "observed_usage": totals,
        "last_scored_at": max((r["observed_at"] for r in terminal.values()), default=None),
        "recipe": asdict(plan.recipe),
        "suite_sha256": suite_sha,
        "expected_case_ids": list(cases),
        "grades": [asdict(g) for g in grades],
        "split": plan.split,
        "qualification": asdict(qualification) if qualification is not None else None,
        "screen_scores": {
            slot: sum(getattr(g, slot) for g in grades)
            for slot in ("left", "right", "adjudicator_alone", "joined")
        }
        if plan.split == "screen"
        else None,
        "meets_probe_target": bool(qualification and qualification.qualified),
        "live_graph_qualified": False,
        "held_cases": sorted(
            (dispatched - terminal.keys())
            | {
                cid
                for cid, row in terminal.items()
                if any(not r["confirmed"] for r in row["receipts"].values())
            }
        ),
        "remaining": len(cases) - len(dispatched),
    }
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot fork-benchmark", description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-policy", type=Path)
    parser.add_argument("--max-new-cases", type=int)
    parser.add_argument("--minimum-available-ram-mib", type=int, default=1024)
    parser.add_argument("--confirm-inference", action="store_true")
    parser.add_argument("--status-only", action="store_true")
    args = parser.parse_args(argv)
    plan = ForkBenchmarkPlan.load(args.plan)
    if args.status_only:
        manifest = json.loads((args.output / "manifest.json").read_text(encoding="utf-8"))
        if (
            manifest.get("recipe_sha256") != plan.recipe.digest
            or manifest.get("split", "qualification") != plan.split
        ):
            parser.error("Status plan does not match retained recipe")
        progress = args.output / "progress.json"
        if not progress.is_file():
            print(json.dumps({"state": "awaiting_first_scored_case"}))
            return 0
        report = json.loads(progress.read_text(encoding="utf-8"))
        print(
            json.dumps(
                {k: v for k, v in report.items() if k not in ("grades", "expected_case_ids")},
                sort_keys=True,
            )
        )
        return 0
    if not args.confirm_inference:
        parser.error("Explicit --confirm-inference required")
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.service_credentials import ServiceCredentials

    policy = HostedPolicy.read(args.provider_policy) if args.provider_policy else None
    for index, target in enumerate(plan.targets):
        if target.backend == "hosted":
            if policy is None or target.provider is None:
                parser.error("Hosted fork requires explicit provider policy")
            rule = policy.rule(
                target.provider, target.model, "adjudication" if index == 2 else plan.role
            )
            if rule.input_microunits_per_million or rule.output_microunits_per_million:
                parser.error("Automatic fork benchmarking is free-only")

    def generate(target: ModelTarget, packet: CompiledPrompt) -> Generation:
        return BenchmarkTransport(
            policy=policy, credentials=ServiceCredentials() if policy else None
        ).request(target, packet)

    if args.minimum_available_ram_mib < 512:
        parser.error("Local benchmark memory reserve must be at least 512 MiB")
    from potbot.evaluation.routing_resources import spare_ram

    def can_start() -> bool:
        if all(t.backend == "hosted" for t in plan.targets):
            return True
        available = spare_ram(args.minimum_available_ram_mib)
        return available is not None and available >= 0

    report = run_fork_benchmark(
        plan,
        args.output,
        generate,
        max_new_cases=args.max_new_cases,
        execution_pin=content_hash(
            {
                "policy": policy.fingerprint if policy else None,
                "minimum_available_ram_mib": args.minimum_available_ram_mib,
            }
        ),
        can_start_case=can_start,
    )
    print(
        json.dumps(
            {k: v for k, v in report.items() if k not in ("grades", "expected_case_ids")},
            sort_keys=True,
        )
    )
    return 0
