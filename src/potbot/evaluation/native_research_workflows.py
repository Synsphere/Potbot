"""Run the research-only pilot on pinned installed sandbox model runtimes.

This controller owns its model processes and receipts. It reuses the existing
native tokenizer, inference adapters, input staging and research replay engine.
There are no model downloads, production-provider calls or authored answers.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import tempfile
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.full_benchmark import (
    ContextBudgetExceeded,
    GeneratedResponseRejected,
    run_episode,
)
from potbot.evaluation.local_campaign import generate_packet, sha256
from potbot.evaluation.research_workflow_runner import (
    research_workflow_session,
    workflow_plan,
)
from potbot.evaluation.sandbox_llama_runtime import LlamaSandboxSettings, SandboxLlamaServer
from potbot.evaluation.sandbox_vllm_runtime import SandboxVllmServer
from potbot.evaluation.tool_use_bench import ToolCall, ToolUseAttempt, pair_tool_attempts


def validate_native_response(response: Any, alias: str) -> None:
    if not isinstance(response, dict) or response.get("model") != alias:
        raise GeneratedResponseRejected("Native response model differs from the pinned alias")
    choices = response.get("choices")
    if (
        not isinstance(choices, list)
        or len(choices) != 1
        or not isinstance(choices[0], dict)
        or choices[0].get("finish_reason") != "stop"
        or not isinstance(choices[0].get("message"), dict)
        or not isinstance(choices[0]["message"].get("content"), str)
    ):
        raise GeneratedResponseRejected("Native model did not return one complete text response")
    usage = response.get("usage")
    if not isinstance(usage, dict) or any(
        type(usage.get(key)) is not int or usage[key] < 0
        for key in ("prompt_tokens", "completion_tokens")
    ):
        raise GeneratedResponseRejected("Native usage is unavailable; original response retained")


def selected_research_cells(
    plan: dict[str, Any], catalog: dict[str, Any]
) -> tuple[tuple[str, str], ...]:
    available = tuple(
        (row["case_id"], interface) for row in catalog["cases"] for interface in ("raw", "guided")
    )
    requested = plan.get("selected_cells")
    if requested is None:
        return available
    if not isinstance(requested, list) or not requested:
        raise StateMismatchError("Selected research cells must be a nonempty list")
    chosen = tuple((row["case_id"], row["interface"]) for row in requested)
    if len(set(chosen)) != len(chosen) or any(key not in available for key in chosen):
        raise StateMismatchError("Selected research cells are duplicated or unavailable")
    return tuple(key for key in available if key in chosen)


def selected_research_profiles(plan: dict[str, Any]) -> tuple[str, ...]:
    profiles = plan.get("workflow_profiles", ["original"])
    allowed = {
        "original",
        "contracts-512",
        "contracts-1024",
        "staged-512",
        "staged-512-v2",
        "evidence-512-v3",
    }
    if (
        not isinstance(profiles, list)
        or not profiles
        or any(not isinstance(name, str) or name not in allowed for name in profiles)
        or len(set(profiles)) != len(profiles)
    ):
        raise StateMismatchError("Research profiles must be distinct supported names")
    return tuple(profiles)


def require_checkpoint(plan: dict[str, Any]) -> dict[str, Any]:
    """Do not acquire hardware while the other campaign owns its runtime."""
    state = json.loads(Path(plan["campaign_state"]).read_bytes())
    if state["run_id"] != plan["checkpointed_run_id"] or state["status"] != "checkpointed":
        raise StateMismatchError("Broader benchmark campaign is not at its approved checkpoint")
    stop = json.loads(Path(plan["campaign_checkpoint_request"]).read_bytes())
    if stop["run_id"] != state["run_id"] or stop.get("owner") != "research-chat-01a20eab":
        raise StateMismatchError("Checkpoint request ownership changed")
    active = next(row for row in reversed(state["models"]) if row["phase"] == "checkpointed")
    shutdown = json.loads(
        (Path(plan["campaign_output"]) / active["id"] / "runtime-shutdown.json").read_bytes()
    )
    if shutdown.get("exit_verified") is not True or shutdown.get("socket_removed") is not True:
        raise StateMismatchError("Previous model runtime shutdown is unverified")
    return {"state": state, "shutdown": shutdown, "checkpoint_request": stop}


class NativeResearchGenerator:
    def __init__(
        self,
        server: Any,
        alias: str,
        engine: str,
        effort: str,
        plan: dict[str, Any],
        receipts: Path,
    ) -> None:
        self.server, self.alias, self.engine, self.effort = server, alias, engine, effort
        self.plan, self.receipts = plan, receipts
        receipts.mkdir(exist_ok=False)
        self.requests = self.accepted = 0

    def __call__(
        self,
        messages: list[Any],
        seed: int,
        *,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        if len(json.dumps(messages, ensure_ascii=False).encode()) > 32768:
            raise ContextBudgetExceeded("Research prompt exceeds its 32768-byte input allowance")
        if self.requests >= self.plan["max_model_requests"]:
            raise ContextBudgetExceeded("Research generation allowance exhausted")
        index = self.requests
        self.requests += 1
        maximum = self.plan["max_output_tokens_per_request"]
        requested = maximum if max_tokens is None else max_tokens
        if type(requested) is not int or not 32 <= requested <= maximum:
            raise StateMismatchError("Requested output allowance exceeds the pinned plan")
        packet = {"messages": messages, "seed": seed, "max_tokens": requested}
        if schema is not None:
            packet["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "potbot_research_action", "strict": True, "schema": schema},
            }
        intent = {"phase": "possibly_dispatched", "packet": packet, "started_at": time.time()}
        save_json(self.receipts / f"{index:04d}-intent.json", intent)
        started = time.monotonic()
        try:
            response: dict[str, Any] = generate_packet(
                self.server, self.alias, self.engine, packet, reasoning_effort=self.effort
            )
            save_json(
                self.receipts / f"{index:04d}-response.json",
                {"response": response, "seconds": time.monotonic() - started},
            )
            validate_native_response(response, self.alias)
            self.accepted += 1
            return response
        except BaseException as error:
            save_json(
                self.receipts / f"{index:04d}-failure.json",
                {"type": type(error).__name__, "error": str(error), "retry_attempted": False},
            )
            raise


def run_model(
    plan: dict[str, Any],
    model: dict[str, Any],
    stager: Any,
    publish: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    root = Path(plan["root"])
    directory = root / "output" / model["id"]
    directory.mkdir(exist_ok=False)
    row: dict[str, Any] = {
        "id": model["id"],
        "name": model["name"],
        "phase": "staging",
        "episodes": [],
    }
    publish(row)
    server: Any = None
    overrides: dict[str, Any] = {}
    catalog = json.loads((Path(plan["source"]) / plan["catalog"]).read_bytes())
    corpus = json.loads((Path(plan["source"]) / plan["corpus"]).read_bytes())
    generator = None
    profiles = selected_research_profiles(plan)
    try:
        if "lora" in model:
            raise StateMismatchError("This workflow only supports unadapted checkpoints")
        require_checkpoint(plan)
        if model.get("current_manifest_path"):
            manifest = Path(model["current_manifest_path"])
            if sha256(manifest) != model["current_manifest_sha256"]:
                raise StateMismatchError("Current installed manifest changed")
        # The shared AWQ cleanup helper requires the campaign output contract.
        overrides = stager(model, {**plan, "output": str(root / "output")})
        row["phase"] = "qualifying_runtime"
        publish(row)
        if model["runtime"] == "llama.cpp":
            weights = Path(overrides["weights_path"])
            if (
                weights.stat().st_size != model["weights_bytes"]
                or sha256(weights) != model["weights_sha256"]
            ):
                raise StateMismatchError("Staged weights differ from their pinned identity")
            settings = LlamaSandboxSettings(
                context_tokens=8192,
                output_tokens=plan.get("max_output_tokens_per_request", 512),
                gpu_layers="auto",
                cuda_graphs=False,
                cpu_moe_layers=model.get("cpu_moe_layers"),
                repack_weights=model.get("repack_weights", True),
                load_mode=model.get("load_mode", "auto"),
            )
            runtime = plan["llama_runtime"]
            alias = model["name"]
            server = SandboxLlamaServer(
                runtime=Path(runtime["runtime"]),
                executable=Path(runtime["server"]),
                model=weights,
                ipc=Path(plan["ipc_root"]) / model["id"],
                log=directory / "server.log",
                alias=alias,
                settings=settings,
                **(
                    {"benchmark_cache_policy": plan["llama_benchmark_cache_policy"]}
                    if "llama_benchmark_cache_policy" in plan
                    else {}
                ),
            )
            save_json(directory / "isolation.json", server.qualify())
            save_json(directory / "startup.json", server.start(timeout=900))
            log = (directory / "server.log").read_text(errors="replace")
            offload = re.findall(r"offloaded (\d+)/(\d+) layers to GPU", log)
            if not offload or int(offload[-1][0]) <= 0:
                raise CapabilityUnavailableError("Requested GPU runtime offloaded no model layers")
            row.update(settings=asdict(settings), gpu_layers=list(map(int, offload[-1])))
        else:
            checkpoint = Path(overrides["checkpoint_path"])
            for name, identity in model["checkpoint_receipt"]["files"].items():
                file = checkpoint / name
                if file.stat().st_size != identity["bytes"] or sha256(file) != identity["sha256"]:
                    raise StateMismatchError("Staged AWQ checkpoint differs")
            alias = model["id"]
            server = SandboxVllmServer(
                runtime=Path(overrides["runtime"]),
                bulk_packages=Path(overrides["bulk_packages"]),
                checkpoint=checkpoint,
                ipc=Path(plan["ipc_root"]) / model["id"],
                cache=root / "models/cache" / model["id"],
                log=directory / "server.log",
                alias=alias,
                gpu_fraction=overrides["gpu_fraction"],
                structured_output_backend=plan.get("structured_output_backend"),
            )
            save_json(directory / "isolation.json", server.qualify())
            save_json(directory / "startup.json", server.start(timeout=900))
            row["gpu_fraction"] = overrides["gpu_fraction"]
            row["structured_output_backend"] = plan.get("structured_output_backend", "auto")
        revision = "sha256:" + model["weights_sha256"]
        if (
            model["runtime"] == "llama.cpp"
            and getattr(server, "benchmark_cache_policy", None) is not None
        ):
            revision += ";benchmark-cache-policy-sha256:" + content_hash(
                server.benchmark_cache_policy.descriptor()
            )
            row["benchmark_cache_policy"] = server.benchmark_cache_policy.descriptor()
        research = workflow_plan(
            catalog,
            corpus,
            model=alias,
            revision=revision,
            base_url="http://127.0.0.1:1/v1",
            max_output_tokens=plan.get("max_output_tokens_per_request", 512),
        )
        research["max_model_requests"] *= len(profiles)
        research["episodes"] *= len(profiles)
        research["workflow_profiles"] = list(profiles)
        research["plan_sha256"] = content_hash(
            {key: value for key, value in research.items() if key != "plan_sha256"}
        )
        save_json(directory / "research-plan.json", research)
        # This readiness request is excluded from workflow scores and timing.
        packet = {
            "messages": [{"role": "user", "content": "Return JSON with ready:true."}],
            "seed": 42,
            "max_tokens": 32,
            "response_format": {"type": "json_object"},
        }
        effort = "none"
        try:
            health = generate_packet(server, alias, model["runtime"], packet)
        except CapabilityUnavailableError as error:
            save_json(directory / "readiness-rejection.json", {"error": str(error)})
            if not (
                model["runtime"] == "llama.cpp"
                and "HTTP 400" in str(error)
                and "reasoning" in str(error).lower()
                and "none" in str(error).lower()
            ):
                raise
            effort = "low"
            health = generate_packet(
                server, alias, model["runtime"], packet, reasoning_effort=effort
            )
        save_json(directory / "readiness-response.json", health)
        row.update(
            phase="research",
            runtime_identity_authenticated=True,
            native_isolation_qualified=True,
            production_qualified=False,
            reasoning_effort=effort,
        )
        save_json(
            directory / "runtime-profile.json",
            {
                **row,
                "model": model,
                "overrides": {
                    key: str(value) if isinstance(value, Path) else value
                    for key, value in overrides.items()
                },
            },
        )
        generator = NativeResearchGenerator(
            server, alias, model["runtime"], effort, research, directory / "native-responses"
        )
        records = []
        selected = selected_research_cells(plan, catalog)
        for case in catalog["cases"]:
            for interface in ("raw", "guided"):
                if (case["case_id"], interface) not in selected:
                    continue
                for profile in profiles:
                    require_checkpoint(plan)
                    suffix = "" if profile == "original" else "-" + profile
                    row["active_episode"] = case["case_id"] + "-" + interface + suffix
                    publish(row)
                    kwargs = dict(
                        row=case,
                        catalog=catalog,
                        corpus=corpus,
                        directory=directory / row["active_episode"],
                        model_id=model["id"],
                        revision=revision,
                        interface=interface,
                        trial=1,
                        generate=generator,
                    )
                    if profile == "original":
                        result = run_episode(**kwargs, session_factory=research_workflow_session)
                    elif profile == "evidence-512-v3":
                        from potbot.evaluation.evidence_research import run_evidence_episode

                        result = run_evidence_episode(**kwargs, profile=profile)
                    else:
                        from potbot.evaluation.small_model_research import run_small_model_episode

                        result = run_small_model_episode(**kwargs, profile=profile)
                    result["profile"] = profile
                    records.append(result)
                    row["episodes"].append(
                        {
                            key: result[key]
                            for key in (
                                "case_id",
                                "interface",
                                "profile",
                                "terminal",
                                "assessment",
                                "elapsed_seconds",
                                "generation_requests",
                                "diagnostics",
                            )
                        }
                    )
                    publish(row)
        attempts = tuple(
            ToolUseAttempt(
                **{
                    **record["attempt"],
                    "plan": tuple(record["attempt"]["plan"]),
                    "calls": tuple(ToolCall(**call) for call in record["attempt"]["calls"]),
                }
            )
            for record in records
        )
        pairs = {
            profile: pair_tool_attempts(
                tuple(
                    attempt
                    for attempt, record in zip(attempts, records, strict=True)
                    if record["profile"] == profile
                )
            )
            for profile in profiles
        }
        row.update(
            phase="completed", pairs=pairs["original"] if profiles == ("original",) else pairs
        )
    except Exception as error:
        row.update(
            phase="unavailable_or_interrupted", error_type=type(error).__name__, error=str(error)
        )
        save_json(
            directory / "failure.json",
            {**row, "traceback": traceback.format_exc(), "retry_attempted": False},
        )
    finally:
        row["generation_requests"] = generator.requests if generator else 0
        row["accepted_model_responses"] = generator.accepted if generator else 0
        row["model_performance_measured"] = bool(generator and generator.accepted)
        if server is not None:
            shutdown = server.close()
            save_json(directory / "runtime-shutdown.json", shutdown)
            if shutdown.get("exit_verified") is not True:
                raise StateMismatchError("Owned model exit unverified; halt before another launch")
        stager.cleanup(model, overrides)
        save_json(directory / "summary.json", row)
        publish(row)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-plan-sha256", required=True)
    args = parser.parse_args(argv)
    plan = json.loads(args.plan.read_bytes())
    if content_hash(plan) != args.expected_plan_sha256:
        raise StateMismatchError("Exact native research campaign plan changed")
    if os.getuid() != 1000 or plan["schema"] != "potbot.native-research-campaign/1":
        raise StateMismatchError("Native research execution must remain the unprivileged owner")
    root = Path(plan["root"])
    if root.resolve() != root or args.plan.resolve() != root / "plan.json":
        raise StateMismatchError("Research workspace ownership differs")
    for name, expected in plan["source_sha256"].items():
        path = Path(plan["source"]) / name
        if path.is_symlink() or ".." in Path(name).parts or sha256(path) != expected:
            raise StateMismatchError("Frozen research source changed: " + name)
    helper = Path(plan["staging_helper"])
    if sha256(helper) != plan["staging_helper_sha256"]:
        raise StateMismatchError("Canonical native input staging helper changed")
    checkpoint = require_checkpoint(plan)
    save_json(root / "campaign-checkpoint-qualified.json", checkpoint)
    (root / "output").mkdir(exist_ok=False)
    (root / "scratch").mkdir(exist_ok=False)
    Path(plan["ipc_root"]).mkdir(mode=0o700, exist_ok=False)
    os.chdir(root)
    os.environ["TMPDIR"] = str(root / "scratch")
    tempfile.tempdir = None
    spec = importlib.util.spec_from_file_location("research_native_inputs", helper)
    if spec is None or spec.loader is None:
        raise StateMismatchError("Pinned native input staging helper could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stager = module.NativeInputs(root, "research-01a20eab-20261129")
    state: dict[str, Any] = {
        "schema": "potbot.native-research-progress/1",
        "plan_sha256": args.expected_plan_sha256,
        "status": "running",
        "started_at": time.time(),
        "pid": os.getpid(),
        "planned_models": len(plan["models"]),
        "planned_episodes": len(
            selected_research_cells(
                plan, json.loads((Path(plan["source"]) / plan["catalog"]).read_bytes())
            )
        )
        * len(plan["models"])
        * len(selected_research_profiles(plan)),
        "models": [],
    }

    def publish(row: dict[str, Any]) -> None:
        state["active_model"] = row
        state["updated_at"] = time.time()
        save_json(root / "progress.json", state)
        print(
            json.dumps(
                {
                    "model": row["name"],
                    "phase": row["phase"],
                    "episodes": len(row["episodes"]),
                    "active": row.get("active_episode"),
                }
            ),
            flush=True,
        )

    for model in plan["models"]:
        state["models"].append(run_model(plan, model, stager, publish))
        save_json(root / "progress.json", state)
    state.update(status="completed", finished_at=time.time())
    save_json(root / "progress.json", state)
    save_json(root / "summary.json", state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
