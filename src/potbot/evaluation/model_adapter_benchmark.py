"""Evaluate model-specific prompt and output contracts without changing original scores."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoutingTargets,
    _wilson_lower,
)
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.benchmark_journal import CheckpointRequested, run_grid, save_json
from potbot.evaluation.fork_benchmark import SYSTEM, _packet, _terminal
from potbot.evaluation.routing_probes import LEVELS, Probe, probe, sample_size
from potbot.evaluation.verified_record_probes import verified_record_case
from potbot.models.model_io_adapters import (
    EXTRACTION_ADAPTERS,
    TEXT_ADAPTERS,
    AnswerContract,
    adapt_input,
    adapt_output,
    compatible,
    contract_from_shape,
)
from potbot.models.prompt_compiler import CompiledPrompt

SUITE = "model-io-adapter-probes-v1"


def contract_for_probe(case: Probe) -> AnswerContract:
    return contract_from_shape(case.structured)


def document_extraction_case(level: str, index: int) -> Probe:
    """Narrow field extraction, not a disguised count/reasoning task."""
    name = f"Fictional record {index:04d}"
    v = index % 97 + 1
    revised = v + 2
    result: dict[str, str | int]
    if level == "simple":
        doc = f"Record {name}. The assigned team is Maple. The verified quantity is {v}."
        result = {"record": name, "team": "Maple", "quantity": v}
    elif level == "standard":
        doc = (
            f"Record {name}. An early draft listed Cedar and {v}. "
            f"The signed final report lists Birch and verified quantity {revised}."
        )
        result = {"record": name, "team": "Birch", "quantity": revised}
    else:
        doc = (
            f"Record {name}. Unverified proposal: Cedar, {v}. "
            f"Signed revision: Elm, {revised}, state confirmed. Later note suggests Oak, {v + 6}; no evidence of approval."
        )
        result = {"record": name, "team": "Elm", "quantity": revised, "state": "confirmed"}
    fields = ", ".join(sorted(result))
    return Probe(
        "Extract the specified verified fields from this document; return only a JSON object with keys "
        + fields
        + ".\nDocument: "
        + doc,
        0,
        result,
    )


@dataclass(frozen=True)
class AdapterPlan:
    target: ModelTarget
    role: str
    difficulty: str
    profile: str
    split: str = "screen"
    fixture: str = "routing"

    def __post_init__(self) -> None:
        if (
            self.role not in MODEL_ROLES
            or self.difficulty not in LEVELS
            or self.profile not in TEXT_ADAPTERS + EXTRACTION_ADAPTERS
            or not compatible(self.profile, self.target.model)
            or self.split not in {"screen", "qualification"}
            or self.fixture not in {"routing", "document_extraction", "verified_record_v2"}
            or (
                self.fixture in {"document_extraction", "verified_record_v2"}
                and self.role != "extraction"
            )
            or (self.profile == "semantic-record-v1" and self.fixture != "verified_record_v2")
            or self.target.backend == "deterministic"
        ):
            raise InvalidInputError("Invalid model-adapter benchmark plan")

    @property
    def cases(self) -> list[tuple[str, Probe]]:
        horizon = sample_size(RoutingTargets().target(self.difficulty))
        return [
            (
                f"{self.role}-{self.fixture}-{self.difficulty}-{i:04d}",
                verified_record_case(self.difficulty, i)
                if self.fixture == "verified_record_v2"
                else document_extraction_case(self.difficulty, i)
                if self.fixture == "document_extraction"
                else probe(self.role, self.difficulty, i),
            )
            for i in (range(564, 576) if self.split == "screen" else range(horizon))
        ]

    @property
    def identity(self) -> str:
        return content_hash(
            {
                "suite": SUITE,
                "target": asdict(self.target),
                "role": self.role,
                "difficulty": self.difficulty,
                "profile": self.profile,
                "split": self.split,
                "fixture": self.fixture,
            }
        )

    @classmethod
    def load(cls, path: Path) -> AdapterPlan:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise InvalidInputError("Adapter plan exceeds bound")
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or not {"target", "role", "difficulty", "profile"} <= set(data)
            or set(data) - {"target", "role", "difficulty", "profile", "split", "fixture"}
        ):
            raise InvalidInputError("Invalid adapter plan")
        return cls(
            ModelTarget.from_dict(data["target"]),
            data["role"],
            data["difficulty"],
            data["profile"],
            data.get("split", "screen"),
            data.get("fixture", "routing"),
        )


def run_adapter(
    plan: AdapterPlan,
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
        raise StateMismatchError("Adapter benchmark already has a writer") from exc
    os.close(fd)
    try:
        return _run(plan, directory, generate, max_new_cases, execution_pin, can_start)
    finally:
        lock.unlink()


def _run(
    plan: AdapterPlan,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    max_new_cases: int | None,
    execution_pin: str | None,
    can_start: Callable[[], bool] | None,
) -> dict[str, Any]:
    cases = dict(plan.cases)
    packets = {}
    cells = []
    frozen = []
    for cid, case in cases.items():
        adapted = adapt_input(
            plan.profile, plan.target.model, SYSTEM, case.prompt, contract_for_probe(case)
        )
        packet = _packet(plan.target, adapted.user, adapted.system)
        packets[cid] = packet
        identity = {"case_id": cid, "profile": plan.profile, "plan_sha256": plan.identity}
        cells.append(
            {
                "identity": identity,
                "packet": {
                    "case_id": cid,
                    "prompt_sha256": packet.identity,
                    "system": packet.system,
                    "user": packet.user,
                },
            }
        )
        frozen.append({"id": cid, "reference": asdict(case), "input_sha256": adapted.digest})
    manifest = {
        "suite": SUITE,
        "plan_sha256": plan.identity,
        "target": json.loads(canonical_json(asdict(plan.target))),
        "profile": plan.profile,
        "role": plan.role,
        "difficulty": plan.difficulty,
        "split": plan.split,
        "fixture": plan.fixture,
        "cases": frozen,
        "suite_sha256": content_hash(frozen),
        "execution_pin": execution_pin,
    }
    new_count = 0

    def progress(_: int) -> None:
        nonlocal new_count
        new_count += 1

    def stop() -> bool:
        return bool(
            (max_new_cases is not None and new_count >= max_new_cases)
            or (can_start is not None and not can_start())
        )

    def invoke(request: dict[str, Any]) -> dict[str, Any]:
        p = packets[request["case_id"]]
        gen = generate(plan.target, p)
        if not _terminal(plan.target, gen):
            raise StateMismatchError("Adapter reply identity or receipt unavailable")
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
    grades = []
    dispatched = set()
    held = set()
    journal = directory / "journal.jsonl"
    if journal.exists():
        for line in journal.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            cid = row["case_id"]
            if row["phase"] == "possibly_dispatched":
                dispatched.add(cid)
            elif row["phase"] == "dispatch_requires_reconciliation":
                held.add(cid)
            elif row["phase"] == "terminal":
                raw_gen = dict(row["response"]["generation"])
                raw_gen["ollama_deployment"] = None
                gen = Generation(**raw_gen)
                if not _terminal(plan.target, gen):
                    raise StateMismatchError("Retained adapter response is not confirmed")
                original = cases[cid]
                normalized = adapt_output(
                    plan.profile,
                    gen.text,
                    contract_for_probe(original),
                    finish_reason=gen.finish_reason,
                )
                strict = gen.finish_reason == "stop" and original.accepts(gen.text)
                transformed = normalized is not None and original.accepts(normalized)
                grades.append(
                    {
                        "case_id": cid,
                        "strict_pass": strict,
                        "adapted_pass": transformed,
                        "normalized": normalized,
                        "finish_reason": gen.finish_reason,
                    }
                )
    held.update(dispatched - {r["case_id"] for r in grades})
    n = len(grades)
    raw_pass = sum(r["strict_pass"] for r in grades)
    adapted_pass = sum(r["adapted_pass"] for r in grades)
    lower = _wilson_lower(adapted_pass, n)
    target = RoutingTargets().target(plan.difficulty) / 100
    report = {
        "suite": SUITE,
        "identity": plan.identity,
        "role": plan.role,
        "difficulty": plan.difficulty,
        "profile": plan.profile,
        "split": plan.split,
        "fixture": plan.fixture,
        "scored": n,
        "horizon": len(cases),
        "strict_passed": raw_pass,
        "adapted_passed": adapted_pass,
        "format_recovered": sum(r["adapted_pass"] and not r["strict_pass"] for r in grades),
        "lower_bound": lower,
        "target": target,
        "held_cases": sorted(held),
        "remaining": len(cases) - len(dispatched),
        "meets_adapter_probe_target": plan.split == "qualification"
        and n == len(cases)
        and not held
        and lower >= target,
        "live_graph_qualified": False,
        "grades": grades,
    }
    save_json(directory / "report.json", report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot model-adapter-benchmark", description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-policy", type=Path)
    parser.add_argument("--max-new-cases", type=int)
    parser.add_argument("--confirm-inference", action="store_true")
    args = parser.parse_args(argv)
    if not args.confirm_inference:
        parser.error("Explicit --confirm-inference required")
    plan = AdapterPlan.load(args.plan)
    from potbot.evaluation.routing_resources import spare_ram
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.service_credentials import ServiceCredentials

    policy = HostedPolicy.read(args.provider_policy) if args.provider_policy else None
    if plan.target.backend == "hosted":
        if policy is None or plan.target.provider is None:
            parser.error("Hosted adapter benchmark requires policy")
        rule = policy.rule(plan.target.provider, plan.target.model, plan.role)
        if rule.input_microunits_per_million or rule.output_microunits_per_million:
            parser.error("Automatic adapter benchmark is free only")
    transport = BenchmarkTransport(
        policy=policy, credentials=ServiceCredentials() if policy else None
    )

    def can_start() -> bool:
        value = spare_ram(1024)
        return plan.target.backend == "hosted" or (value is not None and value >= 0)

    report = run_adapter(
        plan,
        args.output,
        transport.request,
        max_new_cases=args.max_new_cases,
        execution_pin=policy.fingerprint if policy else None,
        can_start=can_start,
    )
    print(json.dumps({k: v for k, v in report.items() if k != "grades"}, sort_keys=True))
    return 0
