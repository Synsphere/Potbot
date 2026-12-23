"""Matched raw and adapted replay of the unchanged public 157-case corpus."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget, rubric_score
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.benchmark_journal import CheckpointRequested, run_grid, save_json
from potbot.evaluation.fork_benchmark import _packet, _terminal
from potbot.evaluation.public_workflow_cases import (
    COUNTS,
    SOURCE_CASES_SHA256,
    prepare_public_workflow_suite,
)
from potbot.models.model_io_adapters import TEXT_ADAPTERS, compatible
from potbot.models.prompt_compiler import CompiledPrompt

SUITE = "public-workflow-adapter-replay-v1"
SYSTEM = "Answer the fictional task. Do not perform actions or call tools."
SCHEMA = '{"type":"object","properties":{"answer":{}},"required":["answer"],"additionalProperties":false}'
FENCE = re.compile(r"\A```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\Z", re.I | re.S)


@dataclass(frozen=True)
class ReplayPlan:
    target: ModelTarget
    profile: str
    categories: tuple[str, ...] = tuple(COUNTS)

    def __post_init__(self) -> None:
        if (
            self.target.backend == "deterministic"
            or self.profile not in TEXT_ADAPTERS
            or self.profile == "raw-v1"
            or not compatible(self.profile, self.target.model)
            or not self.categories
            or len(set(self.categories)) != len(self.categories)
            or set(self.categories) - set(COUNTS)
        ):
            raise InvalidInputError("Invalid public adapter replay plan")

    @classmethod
    def load(cls, path: Path) -> ReplayPlan:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise InvalidInputError("Replay plan exceeds bound")
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or not {"target", "profile"} <= set(data)
            or set(data) - {"target", "profile", "categories"}
            or not isinstance(data.get("categories", []), list)
        ):
            raise InvalidInputError("Invalid replay plan")
        return cls(
            ModelTarget.from_dict(data["target"]),
            data["profile"],
            tuple(data.get("categories", COUNTS)),
        )


def wire(target: ModelTarget, profile: str, task: str) -> CompiledPrompt:
    """The reference answer never enters this function; schema permits any JSON value."""
    if profile == "raw-v1":
        return _packet(target, task, SYSTEM)
    instruction = (
        "Return one JSON object matching "
        + SCHEMA
        + ". Keep the answer's requested JSON value type and list order. No extra keys or prose."
    )
    if profile in {"lfm25-schema-v1", "lfm-extract-schema-v1"}:
        return _packet(target, task, SYSTEM + "\n" + instruction)
    return _packet(target, task + "\n" + instruction, SYSTEM)


def unwrap(raw: str) -> str:
    match = FENCE.fullmatch(raw.strip())
    return match.group(1) if match else raw


def run_replay(
    plan: ReplayPlan,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    *,
    max_new_cases: int | None = None,
    execution_pin: str | None = None,
    can_start: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    if max_new_cases is not None and (type(max_new_cases) is not int or max_new_cases < 1):
        raise InvalidInputError("max_new_cases must be positive")
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "active.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise StateMismatchError("Replay already has a writer") from exc
    os.close(fd)
    try:
        return _run(plan, directory, generate, max_new_cases, execution_pin, can_start)
    finally:
        lock.unlink()


def _run(
    plan: ReplayPlan,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    limit: int | None,
    execution_pin: str | None,
    can_start: Callable[[], bool] | None,
) -> dict[str, Any]:
    cases = {
        c.id: c
        for c in prepare_public_workflow_suite().cases
        if (c.context or {}).get("synthetic_category") in plan.categories
    }
    packets = {}
    cells = []
    manifest = {
        "suite": SUITE,
        "source_cases_sha256": SOURCE_CASES_SHA256,
        "plan": json.loads(canonical_json(asdict(plan))),
        "case_ids": list(cases),
        "execution_pin": execution_pin,
        "development_only": True,
    }
    for index, (cid, case) in enumerate(cases.items()):
        arms = ("raw-v1", plan.profile)
        if index % 2:
            arms = arms[::-1]
        for arm in arms:
            p = wire(plan.target, arm, case.task)
            packets[(cid, arm)] = p
            cells.append(
                {
                    "identity": {"case_id": cid, "profile": arm},
                    "packet": {
                        "case_id": cid,
                        "profile": arm,
                        "system": p.system,
                        "user": p.user,
                        "prompt_sha256": p.identity,
                    },
                }
            )

    count = 0

    def progress(_: int) -> None:
        nonlocal count
        count += 1

    def stop() -> bool:
        return (limit is not None and count >= limit) or (can_start is not None and not can_start())

    def invoke(request: dict[str, Any]) -> dict[str, Any]:
        p = packets[(request["case_id"], request["profile"])]
        gen = generate(plan.target, p)
        if not _terminal(plan.target, gen):
            raise StateMismatchError("Unconfirmed replay reply")
        return {
            "model": plan.target.model,
            "choices": [{"message": {"content": gen.text}, "finish_reason": gen.finish_reason}],
            "generation": asdict(gen),
        }

    try:
        run_grid(
            directory=directory,
            manifest=manifest,
            cells=cells,
            served_alias=plan.target.model,
            generate=invoke,
            should_stop=stop,
            progress=progress,
        )
    except CheckpointRequested:
        pass
    journal = directory / "journal.jsonl"
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    dispatched = set()
    if journal.exists():
        for line in journal.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            cid, arm = key = (row["case_id"], row["profile"])
            if row["phase"] == "possibly_dispatched":
                dispatched.add(key)
            elif row["phase"] == "terminal":
                g = dict(row["response"]["generation"])
                g["ollama_deployment"] = None
                gen = Generation(**g)
                if not _terminal(plan.target, gen) or gen.text != row["raw"]:
                    raise StateMismatchError("Invalid retained reply")
                raw = gen.finish_reason == "stop" and rubric_score(cases[cid], gen.text) == 1
                adapted = (
                    gen.finish_reason == "stop" and rubric_score(cases[cid], unwrap(gen.text)) == 1
                )
                rows[key] = {
                    "strict": raw,
                    "format_only": adapted,
                    "finish_reason": gen.finish_reason,
                    "elapsed_ms": gen.elapsed_ms,
                    "output_sha256": content_hash(gen.text),
                }
    paired = []
    for cid, case in cases.items():
        raw_row = rows.get((cid, "raw-v1"))
        new_row = rows.get((cid, plan.profile))
        if raw_row is not None and new_row is not None:
            paired.append(
                {
                    "case_id": cid,
                    "category": (case.context or {})["synthetic_category"],
                    "control": raw_row,
                    "candidate": new_row,
                }
            )

    def summary(items: list[dict[str, Any]]) -> dict[str, int]:
        return {
            "paired": len(items),
            "raw_control": sum(r["control"]["strict"] for r in items),
            "raw_control_format_only": sum(r["control"]["format_only"] for r in items),
            "adapted_input_strict": sum(r["candidate"]["strict"] for r in items),
            "adapted_input_output": sum(r["candidate"]["format_only"] for r in items),
            "format_recovered": sum(
                r["candidate"]["format_only"] and not r["candidate"]["strict"] for r in items
            ),
            "gains": sum(
                r["candidate"]["format_only"] and not r["control"]["strict"] for r in items
            ),
            "regressions": sum(
                r["control"]["strict"] and not r["candidate"]["format_only"] for r in items
            ),
        }

    report = {
        "suite": SUITE,
        "source_cases_sha256": SOURCE_CASES_SHA256,
        "plan_sha256": content_hash(manifest),
        "profile": plan.profile,
        "horizon": len(cases),
        "unstarted_requests": 2 * len(cases) - len(dispatched),
        "held_requests": sorted([list(k) for k in dispatched - rows.keys()]),
        "totals": summary(paired),
        "categories": {
            cat: summary([r for r in paired if r["category"] == cat]) for cat in plan.categories
        },
        "pairs": paired,
        "development_only": True,
        "live_graph_qualified": False,
    }
    save_json(directory / "report.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="potbot public-adapter-replay", description=__doc__)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--max-new-cases", type=int)
    p.add_argument("--provider-policy", type=Path)
    p.add_argument("--confirm-inference", action="store_true")
    args = p.parse_args(argv)
    if not args.confirm_inference:
        p.error("Explicit --confirm-inference required")
    plan = ReplayPlan.load(args.plan)
    from potbot.evaluation.routing_resources import spare_ram
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.service_credentials import ServiceCredentials

    policy = HostedPolicy.read(args.provider_policy) if args.provider_policy else None
    if plan.target.backend == "hosted":
        if policy is None or plan.target.provider is None:
            p.error("Hosted replay requires provider policy")
        # Check the exact provider and model policy before inference.
        rule = policy.rule(plan.target.provider, plan.target.model)
        if rule.input_microunits_per_million or rule.output_microunits_per_million:
            p.error("Automatic replay must be free")
    transport = BenchmarkTransport(
        policy=policy, credentials=ServiceCredentials() if policy else None
    )

    def can_start() -> bool:
        value = spare_ram(1024)
        return plan.target.backend == "hosted" or (value is not None and value >= 0)

    report = run_replay(
        plan,
        args.output,
        transport.request,
        max_new_cases=args.max_new_cases,
        execution_pin=policy.fingerprint if policy else None,
        can_start=can_start,
    )
    print(json.dumps({k: v for k, v in report.items() if k != "pairs"}, sort_keys=True))
    return 0
