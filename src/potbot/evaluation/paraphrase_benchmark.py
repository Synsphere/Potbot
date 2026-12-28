"""Advisory paraphrase screen with Potbot's existing transport and durable journal."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import asdict
from itertools import permutations
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.advanced_semantic_probes import (
    CALIBRATION,
    NARRATIVE,
    REPEAT,
    calibration_cases,
    narrative_cases,
    repeat_cases,
)
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.benchmark_journal import CheckpointRequested, run_grid, save_json
from potbot.evaluation.blind_evaluator_probes import BLIND, export_ratings, review_cases
from potbot.evaluation.fork_benchmark import SYSTEM, _packet, _terminal
from potbot.evaluation.lexical_confusion_probes import LEXICAL, lexical_cases, lexical_diagnostics
from potbot.evaluation.paraphrase_probes import OUTCOMES, SCHEMA, TIERS, cases, parse_answer
from potbot.evaluation.semantic_probes import (
    DIVERSITY,
    ENTAILMENT,
    RELATIONS,
    diversity_cases,
    entailment_cases,
)
from potbot.models.model_io_adapters import (
    TEXT_ADAPTERS,
    adapt_input,
    adapt_output,
    compatible,
    contract_from_shape,
)
from potbot.models.prompt_compiler import CompiledPrompt


def run_screen(
    target: ModelTarget,
    tier: str,
    split: str,
    profile: str,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    *,
    max_new_cases: int | None = None,
    execution_pin: str | None = None,
    can_start: Callable[[], bool] | None = None,
    suite: str = SCHEMA,
    bank: dict[str, Any] | None = None,
    unit: str = "clause",
    sampling_generate: Callable[[ModelTarget, CompiledPrompt, float, int], Generation]
    | None = None,
    measure_process_memory: bool = False,
    review_index: dict[str, Any] | None = None,
    measure_device_vram: bool = False,
) -> dict[str, Any]:
    if (
        target.backend == "deterministic"
        or "synthesis" not in target.roles
        or (measure_process_memory and target.backend != "loopback_ollama_v1")
        or (measure_device_vram and target.backend == "hosted")
        or profile not in TEXT_ADAPTERS
        or not compatible(profile, target.model)
        or (max_new_cases is not None and (type(max_new_cases) is not int or max_new_cases < 1))
    ):
        raise InvalidInputError("Invalid paraphrase screen plan")
    if (suite == BLIND) != (review_index is not None):
        raise InvalidInputError("Blind review requires a private coordinator index")
    if suite == SCHEMA and bank is None:
        selected = cases(tier, split)
    elif suite == ENTAILMENT and bank is None:
        selected = entailment_cases(tier, split)
    elif suite == LEXICAL and bank is None:
        selected = lexical_cases(tier, split)
    elif suite == CALIBRATION and bank is None:
        selected = calibration_cases(tier, split)
    elif suite == NARRATIVE and bank is None:
        selected = narrative_cases(tier, split)
    elif suite == DIVERSITY and bank is not None and tier == "standard":
        selected = diversity_cases(bank, split, unit)
    elif suite == BLIND and bank is not None and tier == "standard" and split == "screen":
        selected = review_cases(bank, review_index, target)
    elif suite == REPEAT and bank is not None and tier == "standard":
        if target.backend != "loopback_openai" or sampling_generate is None:
            raise InvalidInputError(
                "Repeat sampling requires explicit loopback OpenAI sampling transport"
            )
        selected = repeat_cases(bank, split, unit)
    else:
        raise InvalidInputError("Invalid semantic benchmark suite/bank combination")
    probes = {c.case_id: c for c in selected}
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "active.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise StateMismatchError("Paraphrase benchmark already has a writer") from exc
    os.close(fd)
    try:
        report = _run(
            target,
            tier,
            split,
            profile,
            directory,
            generate,
            probes,
            max_new_cases,
            execution_pin,
            can_start,
            suite,
            sampling_generate,
            measure_process_memory,
            measure_device_vram,
        )
        if suite == BLIND:
            save_json(directory / "model-ratings.json", export_ratings(bank, report))
        return report
    finally:
        lock.unlink()


def _run(
    target: ModelTarget,
    tier: str,
    split: str,
    profile: str,
    directory: Path,
    generate: Callable[[ModelTarget, CompiledPrompt], Generation],
    probes: dict[str, Any],
    max_new_cases: int | None,
    execution_pin: str | None,
    can_start: Callable[[], bool] | None,
    suite: str = SCHEMA,
    sampling_generate: Callable[[ModelTarget, CompiledPrompt, float, int], Generation]
    | None = None,
    measure_process_memory: bool = False,
    measure_device_vram: bool = False,
) -> dict[str, Any]:
    fixture_digest = content_hash([asdict(c) for c in probes.values()])
    identity = content_hash(
        [SCHEMA, asdict(target), tier, split, profile]
        if suite == SCHEMA
        else [suite, asdict(target), tier, split, profile, fixture_digest]
    )
    sampling = (
        {cid: {"temperature": 0.7, "seed": 4200 + int(cid.rsplit("-", 1)[1])} for cid in probes}
        if suite == REPEAT
        else {}
    )
    # New evidence configurations require separate output directories. Do not
    # alter any existing default v1/v2 manifest identities.
    if sampling or measure_process_memory or measure_device_vram:
        identity = content_hash([identity, sampling, measure_process_memory, measure_device_vram])
    packets = {}
    contracts = {}
    cells = []
    frozen = []
    for cid, case in probes.items():
        contract = contract_from_shape({case.answer_key: ""})
        adapted = adapt_input(profile, target.model, SYSTEM, case.prompt, contract)
        packet = _packet(target, adapted.user, adapted.system)
        packets[cid] = packet
        contracts[cid] = contract
        cells.append(
            {
                "identity": {"case_id": cid, "profile": profile, "plan_sha256": identity},
                "packet": {
                    "case_id": cid,
                    "prompt_sha256": packet.identity,
                    "system": packet.system,
                    "user": packet.user,
                    **({"sampling": sampling[cid]} if cid in sampling else {}),
                },
            }
        )
        frozen.append({"id": cid, "reference": asdict(case), "input_sha256": adapted.digest})
    manifest = {
        "suite": suite,
        "plan_sha256": identity,
        "target": json.loads(canonical_json(asdict(target))),
        "profile": profile,
        "role": "synthesis",
        "difficulty": tier,
        "split": split,
        "fixture": suite,
        "cases": frozen,
        "suite_sha256": content_hash(frozen),
        "execution_pin": execution_pin,
        **({"sampling": sampling} if sampling else {}),
        **({"measure_process_memory": True} if measure_process_memory else {}),
        **({"measure_device_vram": True} if measure_device_vram else {}),
    }
    # Journal reload compares JSON values; normalize tuples to lists before
    # the first write as well as subsequent manifest checks.
    manifest = json.loads(canonical_json(manifest))
    count = 0

    def progress(_: int) -> None:
        nonlocal count
        count += 1

    def stop() -> bool:
        return bool(
            (max_new_cases is not None and count >= max_new_cases)
            or (can_start is not None and not can_start())
        )

    def invoke(request: dict[str, Any]) -> dict[str, Any]:
        cid = request["case_id"]

        def call():
            if cid in sampling:
                assert sampling_generate is not None
                settings = sampling[cid]
                return sampling_generate(
                    target, packets[cid], settings["temperature"], settings["seed"]
                )
            return generate(target, packets[cid])

        telemetry = None
        if measure_device_vram:
            from potbot.evaluation.device_memory_probe import measure_device

            gen, telemetry = measure_device(call)
        else:
            gen = call()
        if not _terminal(target, gen):
            raise StateMismatchError("Paraphrase reply identity or receipt unavailable")
        return {
            "model": target.model,
            "choices": [{"message": {"content": gen.text}, "finish_reason": gen.finish_reason}],
            "generation": asdict(gen),
            **({"device_vram": telemetry} if telemetry is not None else {}),
        }

    try:
        run_grid(
            directory=directory,
            manifest=manifest,
            cells=cells,
            served_alias=target.model,
            generate=invoke,
            should_stop=stop,
            progress=progress,
        )
    except CheckpointRequested:
        pass
    grades = []
    deployments = []
    dispatched: set[str] = set()
    held: set[str] = set()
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
                raw = dict(row["response"]["generation"])
                # Older journals contain asdict() data, not the versioned API
                # serialization. Rebuild typed samples for resource summaries.
                deployment = raw.pop("ollama_deployment", None)
                if deployment is not None:
                    from potbot.evaluation.agentic_ollama_measurements import OllamaDeploymentSample
                    from potbot.evaluation.agentic_ollama_process import OllamaProcessMemory

                    deployment = dict(deployment)
                    process = deployment.pop("process_memory", None)
                    sample = OllamaDeploymentSample(
                        **deployment,
                        process_memory=(
                            OllamaProcessMemory(**process) if process is not None else None
                        ),
                    )
                    if (
                        target.backend != "loopback_ollama_v1"
                        or sample.manifest_revision != target.revision
                    ):
                        raise StateMismatchError("Memory sample does not match benchmark target")
                    deployments.append(sample)
                    raw["ollama_deployment"] = sample
                gen = Generation(**raw)
                if not _terminal(target, gen):
                    raise StateMismatchError("Retained paraphrase response is not confirmed")
                case = probes[cid]
                adapted = adapt_output(
                    profile, gen.text, contracts[cid], finish_reason=gen.finish_reason
                )
                grades.append(
                    {
                        "case_id": cid,
                        "mode": case.mode,
                        "category": case.category,
                        "outcome": case.outcome(adapted),
                        "strict_outcome": case.outcome(
                            gen.text if gen.finish_reason == "stop" else None
                        ),
                        "elapsed_ms": gen.elapsed_ms,
                        "input_tokens": gen.input_tokens,
                        "output_tokens": gen.output_tokens,
                        "billed_microunits": gen.billed_microunits,
                        "adapted": adapted,
                        **(
                            {"device_vram": row["response"]["device_vram"]}
                            if "device_vram" in row["response"]
                            else {}
                        ),
                        **(
                            {
                                "expected_relation": case.relation,
                                "predicted_relation": parse_answer(adapted, "relation"),
                            }
                            if case.mode == "entailment"
                            else {}
                        ),
                    }
                )
    held.update(dispatched - {r["case_id"] for r in grades})
    modes = {}
    for mode in dict.fromkeys(c.mode for c in probes.values()):
        selected = [g for g in grades if g["mode"] == mode]
        planned = sum(c.mode == mode for c in probes.values())
        counts = {key: sum(g["outcome"] == key for g in selected) for key in OUTCOMES}
        modes[mode] = {
            "planned": planned,
            "scored": len(selected),
            "outcomes": counts,
            "known_correct_fraction_of_scored": counts["correct"] / len(selected)
            if selected
            else None,
            "unreviewed_fraction_of_scored": counts["needs_review"] / len(selected)
            if selected
            else None,
            "elapsed_ms_total": sum(g["elapsed_ms"] for g in selected),
        }
    if "entailment" in modes:
        selected = [g for g in grades if g["mode"] == "entailment"]
        modes["entailment"]["confusion"] = {
            gold: {
                pred: sum(
                    g["expected_relation"] == gold
                    and (
                        g["predicted_relation"]
                        if g["predicted_relation"] in (*RELATIONS, "uncertain")
                        else "invalid"
                    )
                    == pred
                    for g in selected
                )
                for pred in (*RELATIONS, "uncertain", "invalid")
            }
            for gold in RELATIONS
        }
    if suite == LEXICAL:
        modes["entailment"]["lexical_diagnostics"] = lexical_diagnostics(probes, grades)
    if suite == NARRATIVE:
        modes["ordering"]["cases_accepting_multiple_orders"] = sum(
            sum(c.valid_order(p) for p in permutations(c.labels)) > 1 for c in probes.values()
        )
    from potbot.evaluation.agentic_ollama_measurements import deployment_sample_statistics

    report = {
        "schema": suite,
        "fixture_sha256": fixture_digest,
        "identity": identity,
        "suite_sha256": manifest["suite_sha256"],
        "target": manifest["target"],
        "profile": profile,
        "tier": tier,
        "split": split,
        "scored": len(grades),
        "horizon": len(probes),
        "remaining": len(probes) - len(dispatched),
        "held_cases": sorted(held),
        "modes": modes,
        "grades": grades,
        "qualified": False,
        "advisory_only": True,
        **(
            {
                "sampling": sampling,
                "sampling_note": "Requested local settings; backend compliance is not independently verified.",
            }
            if sampling
            else {}
        ),
        "ollama_deployment": deployment_sample_statistics(deployments),
        "limitations": "Finite reference matches; novel paraphrases need independent review. "
        "Templated fixtures do not establish open-ended model quality.",
    }
    save_json(directory / "report.json", report)
    review = [
        {
            "review_id": content_hash([g["case_id"], g["adapted"]]),
            "source": probes[g["case_id"]].source,
            "candidate": json.loads(g["adapted"])["paraphrase"],
        }
        for g in grades
        if g["mode"] == "generation" and g["outcome"] == "needs_review"
    ]
    save_json(directory / "review.json", {"schema": suite + "-review", "items": review})
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target", type=Path, required=True, help="Existing exact ModelTarget JSON"
    )
    parser.add_argument("--tier", choices=TIERS, required=True)
    parser.add_argument("--split", choices=("screen", "extended"), default="screen")
    parser.add_argument("--profile", default="raw-v1")
    parser.add_argument(
        "--suite",
        choices=(SCHEMA, ENTAILMENT, DIVERSITY, LEXICAL, CALIBRATION, NARRATIVE, REPEAT, BLIND),
        default=SCHEMA,
    )
    parser.add_argument(
        "--bank", type=Path, help="Verified public ByteFables bank, never private data"
    )
    parser.add_argument(
        "--review-index", type=Path, help="Private coordinator index for blind review"
    )
    parser.add_argument("--unit", choices=("clause", "story"), default="clause")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--provider-policy", type=Path)
    parser.add_argument("--max-new-cases", type=int)
    parser.add_argument(
        "--measure-device-vram",
        action="store_true",
        help="Opt-in whole-device NVIDIA sampled VRAM, local targets only",
    )
    parser.add_argument(
        "--measure-process-memory",
        action="store_true",
        help="Existing native Ollama process peak RSS measurement",
    )
    parser.add_argument("--confirm-inference", action="store_true")
    args = parser.parse_args(argv)
    if not args.confirm_inference:
        parser.error("Explicit --confirm-inference required")
    with args.target.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        parser.error("Target file exceeds bound")
    target = ModelTarget.from_dict(json.loads(raw))
    from potbot.evaluation.routing_resources import spare_ram
    from potbot.models.hosted_policy import HostedPolicy
    from potbot.service_credentials import ServiceCredentials

    policy = HostedPolicy.read(args.provider_policy) if args.provider_policy else None
    if target.backend == "hosted":
        if policy is None or target.provider is None:
            parser.error("Hosted benchmark requires explicit provider policy")
        rule = policy.rule(target.provider, target.model, "synthesis")
        if rule.input_microunits_per_million or rule.output_microunits_per_million:
            parser.error("Paraphrase screening permits free hosted calls only")
    bank = None
    if args.bank:
        with args.bank.open("rb") as stream:
            raw_bank = stream.read(1_000_001)
        if len(raw_bank) > 1_000_000:
            parser.error("Fixture bank exceeds bound")
        bank = json.loads(raw_bank)
    if (args.suite in (DIVERSITY, REPEAT, BLIND)) != (bank is not None):
        parser.error(
            "Diversity/repeat/blind suites require the public bank or packet; other suites forbid it"
        )
    if (args.suite == BLIND) != (args.review_index is not None):
        parser.error("Blind review requires --review-index; other suites forbid it")
    review_index = None
    if args.review_index:
        if args.review_index.stat().st_size > 64_000_000:
            parser.error("Review index exceeds bound")
        review_index = json.loads(args.review_index.read_text(encoding="utf-8"))
    if args.suite == REPEAT and target.backend != "loopback_openai":
        parser.error("Explicit repeat sampling is currently loopback OpenAI only")
    if args.measure_device_vram and target.backend == "hosted":
        parser.error("Whole-device VRAM measurement requires a local target")
    if args.measure_process_memory and target.backend != "loopback_ollama_v1":
        parser.error("Process memory measurement requires native Ollama")
    transport = BenchmarkTransport(
        policy=policy,
        credentials=ServiceCredentials() if policy else None,
        measure_process_memory=args.measure_process_memory,
    )
    from potbot.evaluation.sampled_loopback import request_sampled

    def can_start() -> bool:
        available = spare_ram(1024)
        return target.backend == "hosted" or (available is not None and available >= 0)

    report = run_screen(
        target,
        args.tier,
        args.split,
        args.profile,
        args.output,
        transport.request,
        max_new_cases=args.max_new_cases,
        execution_pin=policy.fingerprint if policy else None,
        can_start=can_start,
        suite=args.suite,
        bank=bank,
        unit=args.unit,
        sampling_generate=lambda t, p, temp, seed: request_sampled(transport, t, p, temp, seed),
        measure_process_memory=args.measure_process_memory,
        review_index=review_index,
        measure_device_vram=args.measure_device_vram,
    )
    print(json.dumps({k: v for k, v in report.items() if k != "grades"}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
