"""One-model-at-a-time continuation of an installed-model sandbox campaign."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoleSuite, prompt_for_case, rubric_score
from potbot.evaluation.benchmark_journal import CheckpointRequested, run_grid, save_json
from potbot.evaluation.benchmark_session import BenchmarkSession
from potbot.evaluation.full_benchmark import (
    ContextBudgetExceeded,
    GeneratedResponseRejected,
    run_episode,
)
from potbot.evaluation.model_judge_runner import run_model_judge
from potbot.evaluation.python_app_replay import python_app_session
from potbot.evaluation.sandbox_llama_runtime import LlamaSandboxSettings, SandboxLlamaServer
from potbot.evaluation.sandbox_vllm_runtime import SandboxVllmServer
from potbot.evaluation.specialist_lora import SpecialistLora
from potbot.evaluation.steering_runner import run_steering_model
from potbot.evaluation.workflow_replay import workflow_session


def load(path: str | Path) -> Any:
    return json.loads(Path(path).read_bytes())


def sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(8 * 1024**2):
            digest.update(block)
    return digest.hexdigest()


def pinned_specialist(model: dict[str, Any]) -> SpecialistLora | None:
    adapter = SpecialistLora.for_model(model)
    if adapter is not None and model.get("identity_sha256") != adapter.identity:
        raise StateMismatchError("Specialist target must use its composite model identity")
    return adapter


def inspect_specialist_inputs(plan_path: Path) -> dict[str, Any]:
    """Verify configured specialist inputs offline and emit copyable identity pins."""
    plan = load(plan_path)
    models: list[dict[str, Any]] = []
    for entry in plan["models"]:
        adapter = SpecialistLora.for_model(entry)
        if adapter is None:
            continue
        base = Path(entry["weights_path"])
        if (
            not base.is_absolute()
            or base.resolve() != base
            or not base.is_file()
            or base.stat().st_size != entry["weights_bytes"]
            or sha256(base) != adapter.base_sha256
        ):
            raise StateMismatchError("Specialist base checkpoint differs from the pin")
        adapter.verify_file(base)
        models.append(
            {
                "id": entry["id"],
                "identity_sha256": adapter.identity,
                "configured_identity_matches": entry.get("identity_sha256") == adapter.identity,
                **adapter.evidence(),
            }
        )
    return {"models": models, "network_started": False, "qualified": False}


def verify_episode(
    path: Path, model_id: str, case_id: str, trial: int, interface: str
) -> dict[str, Any]:
    record: dict[str, Any] = load(path / "result.json")
    cleanup = load(path / "cleanup.json")
    if (
        record["model_id"] != model_id
        or record["case_id"] != case_id
        or record["trial"] != trial
        or record["interface"] != interface
        or not record["assessment"]["independently_verified"]
        or not cleanup.get("owned_fixture_closed")
        or not cleanup.get("caller_sentinel_preserved", True)
    ):
        raise StateMismatchError("A retained episode does not match its owned benchmark cell")
    return record


def generate_packet(
    server: SandboxLlamaServer | SandboxVllmServer,
    alias: str,
    engine: str,
    packet: dict[str, Any],
    *,
    reasoning_effort: str = "none",
) -> dict[str, Any]:
    messages = packet["messages"]
    maximum = packet["max_tokens"]
    if engine == "llama.cpp":
        prompt = server.request(
            "POST",
            "/apply-template",
            {
                "messages": messages,
                "add_generation_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        )["prompt"]
        measured = len(
            server.request("POST", "/tokenize", {"content": prompt, "add_special": False})["tokens"]
        )
    else:
        measured = server.request(
            "POST",
            "/tokenize",
            {
                "model": alias,
                "messages": messages,
                "add_generation_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        )["count"]
    if measured > 8192 - maximum - 64:
        raise ContextBudgetExceeded("Native tokenizer measured an oversized benchmark prompt")
    body = {
        "model": alias,
        "messages": messages,
        "max_tokens": maximum,
        "temperature": 0,
        "seed": packet["seed"],
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if engine == "llama.cpp":
        body["reasoning_effort"] = reasoning_effort
        if getattr(server, "benchmark_cache_policy", None) is not None:
            body["cache_prompt"] = False
    if packet.get("response_format") is not None:
        body["response_format"] = packet["response_format"]
    try:
        result = server.request("POST", "/v1/chat/completions", body, timeout=900)
    except CapabilityUnavailableError as error:
        if "HTTP 400" in str(error) and "input is nested more than 64 levels deep" in str(error):
            raise GeneratedResponseRejected(str(error)) from error
        raise
    if result.get("model") != alias:
        raise StateMismatchError("Actual model alias differs from the requested benchmark model")
    return result


def completion_counts(row: dict[str, Any], model: dict[str, Any]) -> bool:
    return (
        row.get("episodes") == (28 if model.get("legacy_component") else 232)
        and row.get("decisions") == (0 if model.get("legacy_component") else 84)
        and row.get("steering_decisions") == 192
        and row.get("judge_observations") == 70
    )


def evidence_paths(directory: Path, model: dict[str, Any]) -> list[Path]:
    paths = [
        *directory.glob("*/result.json"),
        *directory.glob("*/cleanup.json"),
        directory / "runtime-profile.json",
        directory / "runtime-shutdown.json",
    ]
    for track in (
        ["steering", "judging"]
        if model.get("legacy_component")
        else ["steering", "judging", "planning"]
    ):
        paths.extend(
            directory / track / name for name in ["manifest.json", "summary.json", "journal.jsonl"]
        )
    return paths


def commit_completion(
    directory: Path, model: dict[str, Any], plan_hash: str, row: dict[str, Any]
) -> None:
    if row.get("phase") != "completed" or not completion_counts(row, model):
        raise StateMismatchError("Model completion counts differ")
    if not load(directory / "runtime-shutdown.json").get("exit_verified"):
        raise StateMismatchError("Model process exit was not verified")
    paths = evidence_paths(directory, model)
    expected = 28 if model.get("legacy_component") else 232
    if (
        len(list(directory.glob("*/result.json"))) != expected
        or len(list(directory.glob("*/cleanup.json"))) != expected
    ):
        raise StateMismatchError("Completed model lacks required episode evidence")
    save_json(
        directory / "complete.json",
        dict(
            plan_sha256=plan_hash,
            model_identity=model["identity_sha256"],
            row=row,
            artifact_sha256={str(path.relative_to(directory)): sha256(path) for path in paths},
        ),
    )


def retained_completion(
    directory: Path, model: dict[str, Any], plan_hash: str
) -> dict[str, Any] | None:
    path = directory / "complete.json"
    if not path.exists():
        return None
    done = load(path)
    if (
        done.get("plan_sha256") != plan_hash
        or done.get("model_identity") != model["identity_sha256"]
        or not completion_counts(done["row"], model)
    ):
        raise StateMismatchError("Completed model identity or counts changed")
    expected = {str(path.relative_to(directory)) for path in evidence_paths(directory, model)}
    if set(done["artifact_sha256"]) != expected or not load(
        directory / "runtime-shutdown.json"
    ).get("exit_verified"):
        raise StateMismatchError("Completed model evidence inventory or shutdown differs")
    for name, digest in done["artifact_sha256"].items():
        item = directory / name
        if (
            not item.is_relative_to(directory)
            or ".." in item.parts
            or not item.is_file()
            or sha256(item) != digest
        ):
            raise StateMismatchError("Completed model evidence changed")
    retained: dict[str, Any] = done["row"]
    return retained


def publish_state(path: Path, state: dict[str, Any], mirror: Path | None = None) -> None:
    """Native checkpoints are authoritative; a display mirror is best effort."""
    save_json(path, state)
    if mirror is not None:
        try:
            save_json(mirror, state)
        except OSError as error:
            first_failure = "progress_delivery_error" not in state
            state["progress_delivery_error"] = dict(type=type(error).__name__, error=str(error))
            save_json(path, state)
            if first_failure:
                print(
                    "Progress mirror unavailable; native checkpoints remain authoritative",
                    flush=True,
                )


def campaign(
    plan_path: Path,
    run_id: str,
    *,
    mirror_progress: bool = True,
    native_stop_path: str | Path | None = None,
    runtime_preparer: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    runtime_cleanup: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
) -> int:
    if sys.platform != "linux":
        raise CapabilityUnavailableError("Campaign execution requires Linux isolation")
    import fcntl

    plan = load(plan_path)
    for model in plan["models"]:
        pinned_specialist(model)
    ids = [model["id"] for model in plan["models"]]
    if len(ids) != len(set(ids)):
        raise StateMismatchError("Campaign model IDs must be distinct")
    root = Path(plan["root"])
    source = Path(plan["source"])
    output = Path(plan["output"])
    if (
        root.resolve() != root
        or source.resolve() != source
        or not output.is_relative_to(root / "artifacts")
    ):
        raise StateMismatchError("Campaign paths are not canonical owned workspace paths")
    output.mkdir(parents=True, exist_ok=True)
    lock = (output / "campaign.lock").open("a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise StateMismatchError("This campaign already has a live owner") from error
    plan_hash = content_hash(plan)
    pinned = output / "pinned-plan.json"
    if pinned.exists() and load(pinned) != plan:
        raise StateMismatchError("Campaign plan changed after execution began")
    if not pinned.exists():
        save_json(pinned, plan)
    logs = output / "runs" / run_id
    logs.mkdir(parents=True, exist_ok=False)
    state_path = output / "state.json"
    previous = load(state_path) if state_path.exists() else {}
    if previous and previous.get("plan_sha256") != plan_hash:
        raise StateMismatchError("Campaign state belongs to another plan")
    state = {
        "schema": "potbot.detached-campaign-state/1",
        "status": "starting",
        "owner": "windows-task-scheduler",
        "run_id": run_id,
        "pid": os.getpid(),
        "plan_sha256": plan_hash,
        "started_at": time.time(),
        "planned": plan["totals"],
        "models": [],
        "holds": [],
        "memory_kib": int(Path("/proc/meminfo").read_text().splitlines()[0].split()[1]),
    }

    def publish() -> None:
        mirror = (
            Path(plan["windows_progress_path"])
            if mirror_progress and plan.get("windows_progress_path")
            else None
        )
        publish_state(state_path, state, mirror)

    def stopping() -> bool:
        path = (
            Path(native_stop_path)
            if native_stop_path is not None
            else Path(plan["stop_request_path"])
        )
        return path.exists() and load(path).get("run_id") == run_id

    publish()
    legacy_path = Path(plan["legacy_component"]) / "state.json"
    while True:
        legacy = load(legacy_path)
        if legacy.get("status") == "completed":
            if legacy["episodes"] != 1632 or legacy["decisions"] != 672:
                raise StateMismatchError("Original component matrix completion counts differ")
            break
        if stopping():
            state["status"] = "checkpointed"
            publish()
            return 130
        state.update(
            status="waiting_for_original_component",
            legacy_episodes=legacy.get("episodes"),
            legacy_decisions=legacy.get("decisions"),
        )
        publish()
        if not Path("/proc", str(legacy["pid"])).exists():
            raise StateMismatchError("Prior controller stopped without a completed checkpoint")
        time.sleep(5)
    state.update(status="running", legacy_episodes=1632, legacy_decisions=672)
    publish()
    catalogs = [
        load(root / "examples/tool-use-benchmark/catalog.json"),
        load(root / "examples/research-benchmark/catalog.json"),
    ]
    corpus = load(root / "examples/research-benchmark/replay-corpus.json")
    extended = [
        load(source / "examples/research-benchmark/workflow-catalog.json"),
        load(source / "examples/python-app-benchmark/catalog.json"),
    ]
    worlds = load(source / "examples/research-benchmark/workflow-worlds.json")
    suites = [
        RoleSuite.from_dict(load(root / "examples" / name / "planning-suite.json"))
        for name in ["tool-use-benchmark", "research-benchmark"]
    ]
    steering_suite = RoleSuite.from_dict(load(source / "examples/steering-benchmark/suite.json"))
    judge_catalog = load(source / "examples/model-judge-benchmark/catalog.json")
    verified: dict[str, tuple[int, int, int]] = {}
    for index, model in enumerate(plan["models"]):
        if stopping():
            state["status"] = "checkpointed"
            publish()
            return 130
        directory = output / model["id"]
        directory.mkdir(exist_ok=True)
        expected_episodes = 28 if model.get("legacy_component") else 232
        row = dict(
            id=model["id"],
            model=model["name"],
            runtime=model["runtime"],
            phase="verifying_inputs",
            episodes=0,
            decisions=0,
            steering_decisions=0,
            judge_observations=0,
            expected_episodes=expected_episodes,
        )
        state["models"].append(row)
        publish()
        # Completion markers are checked against retained artifact digests below;
        # a prior process status alone never allows a model to be skipped.
        retained = retained_completion(directory, model, plan_hash)
        if retained is not None:
            row.update(retained)
            publish()
            continue
        server: SandboxLlamaServer | SandboxVllmServer | None = None
        overrides = {}
        try:
            launch = logs / model["id"]
            launch.mkdir()
            if runtime_preparer is not None:
                row["phase"] = "staging_native_inputs"
                publish()
                overrides = runtime_preparer(model, plan)
                row["runtime_overrides"] = {
                    key: str(value) if isinstance(value, Path) else value
                    for key, value in overrides.items()
                }
            adapter = pinned_specialist(model)
            if model["runtime"] == "llama.cpp":
                weights = Path(overrides.get("weights_path", model["weights_path"]))
                info = weights.stat()
                identity = (info.st_size, info.st_mtime_ns, info.st_ino)
                if verified.get(model["weights_sha256"]) != identity:
                    if (
                        info.st_size != model["weights_bytes"]
                        or sha256(weights) != model["weights_sha256"]
                    ):
                        raise StateMismatchError(
                            "Installed weights differ from their pinned identity"
                        )
                    verified[model["weights_sha256"]] = identity
                settings = LlamaSandboxSettings(
                    context_tokens=8192,
                    output_tokens=512,
                    gpu_layers="auto",
                    cuda_graphs=False,
                    cpu_moe_layers=model.get("cpu_moe_layers"),
                    repack_weights=model.get("repack_weights", True),
                    load_mode=model.get("load_mode", "auto"),
                )
                runtime = plan["llama_runtime"]
                server = SandboxLlamaServer(
                    runtime=Path(runtime["runtime"]),
                    executable=Path(runtime["server"]),
                    model=weights,
                    ipc=root / "ipc" / ("j" + run_id[:8] + "m" + str(index)),
                    log=launch / "server.log",
                    alias=model["name"],
                    settings=settings,
                    adapter=adapter,
                    **(
                        {"benchmark_cache_policy": plan["llama_benchmark_cache_policy"]}
                        if "llama_benchmark_cache_policy" in plan
                        else {}
                    ),
                )
                alias = model["name"]
                revision = "sha256:" + model["weights_sha256"]
                if adapter is not None:
                    revision = "specialist-sha256:" + adapter.identity
                    row["specialist"] = adapter.evidence()
                if getattr(server, "benchmark_cache_policy", None) is not None:
                    revision += ";benchmark-cache-policy-sha256:" + content_hash(
                        server.benchmark_cache_policy.descriptor()
                    )
                save_json(launch / "isolation.json", server.qualify())
                save_json(
                    launch / "startup.json",
                    dict(settings=asdict(settings), **server.start(timeout=900)),
                )
                text = (launch / "server.log").read_text(encoding="utf-8", errors="replace")
                offload = re.findall(r"offloaded (\d+)/(\d+) layers to GPU", text)
                if not offload or int(offload[-1][0]) <= 0:
                    raise CapabilityUnavailableError(
                        "Selected GPU configuration did not offload layers"
                    )
                row["gpu_layers"] = list(map(int, offload[-1]))
                row["settings"] = asdict(settings)
                row["cpu_model_buffers_mib"] = re.findall(
                    r"CPU[^\n]*model buffer size\s*=\s*([0-9.]+) MiB", text
                )
            else:
                checkpoint = Path(overrides.get("checkpoint_path", model["checkpoint_path"]))
                for name, info in model["checkpoint_receipt"]["files"].items():
                    file = checkpoint / name
                    if file.stat().st_size != info["bytes"] or sha256(file) != info["sha256"]:
                        raise StateMismatchError("Installed vLLM checkpoint identity changed")
                runtime = plan["vllm_runtime"]
                server = SandboxVllmServer(
                    runtime=Path(overrides.get("runtime", runtime["runtime"])),
                    bulk_packages=Path(overrides.get("bulk_packages", runtime["bulk_packages"])),
                    checkpoint=checkpoint,
                    ipc=root / "ipc" / ("j" + run_id[:8] + "m" + str(index)),
                    cache=root / "models/cache" / ("job-" + run_id[:8] + "m" + str(index)),
                    log=launch / "server.log",
                    alias=model["id"],
                    gpu_fraction=overrides.get("gpu_fraction", 0.78),
                )
                alias = model["id"]
                revision = "hf:" + model["revision"] + ";sha256:" + model["weights_sha256"]
                save_json(launch / "isolation.json", server.qualify())
                save_json(launch / "startup.json", server.start(timeout=900))
            effort = "none"
            health_packet = {
                "messages": [{"role": "user", "content": "Return JSON with ready:true."}],
                "seed": 42,
                "max_tokens": 32,
                "response_format": {"type": "json_object"},
            }
            try:
                health = generate_packet(server, alias, model["runtime"], health_packet)
            except CapabilityUnavailableError as error:
                if (
                    model["runtime"] == "llama.cpp"
                    and "HTTP 400" in str(error)
                    and "reasoning" in str(error).lower()
                    and "none" in str(error).lower()
                ):
                    effort = "low"
                    health = generate_packet(
                        server, alias, model["runtime"], health_packet, reasoning_effort=effort
                    )
                else:
                    raise
            save_json(launch / "unscored-api-probe.json", health)
            row["effective_reasoning_effort"] = effort
            save_json(
                directory / "runtime-profile.json",
                dict(
                    model=model,
                    launch=str(launch),
                    startup=load(launch / "startup.json"),
                    isolation=load(launch / "isolation.json"),
                    effective_reasoning_effort=effort,
                    runtime_overrides=row.get("runtime_overrides", {}),
                ),
            )

            assert server is not None
            running_server = server

            def generate(
                packet: dict[str, Any],
                server: SandboxLlamaServer | SandboxVllmServer = running_server,
                alias: str = alias,
                engine: str = model["runtime"],
                effort: str = effort,
            ) -> dict[str, Any]:
                return generate_packet(server, alias, engine, packet, reasoning_effort=effort)

            def progress(
                field: str, row: dict[str, Any] = row, model_name: str = model["name"]
            ) -> Callable[[int], None]:
                def update(count: int) -> None:
                    row[field] = count
                    publish()
                    if count % 16 == 0:
                        print(f"{model_name}: {field}={count}", flush=True)

                return update

            row["phase"] = "steering_triage"
            publish()
            steering = run_steering_model(
                directory=directory / "steering",
                suite=steering_suite,
                model_id=model["id"],
                revision=revision,
                served_alias=alias,
                generate=lambda messages, seed, schema: generate(
                    dict(messages=messages, seed=seed, max_tokens=32, response_format=schema)
                ),
                should_stop=stopping,
                progress=progress("steering_decisions"),
            )
            row["steering_decisions"] = steering["observations"]
            row["steering_status"] = (
                "completed" if steering["complete"] else "requires_reconciliation"
            )
            row["phase"] = "model_judging"
            publish()
            judging = run_model_judge(
                directory=directory / "judging",
                catalog=judge_catalog,
                model_id=model["id"],
                revision=revision,
                served_alias=alias,
                generate=generate,
                should_stop=stopping,
                progress=progress("judge_observations"),
            )
            row["judge_observations"] = judging["observations"]
            row["judge_status"] = "completed" if judging["complete"] else "requires_reconciliation"
            if not model.get("legacy_component"):
                row["phase"] = "balanced_decisions"
                publish()
                cases = [case for suite in suites for case in suite.cases]
                random.Random(42).shuffle(cases)
                planning_cells = []
                for case in cases:
                    prompt = prompt_for_case(model["name"], case, "generic")
                    planning_cells.append(
                        dict(
                            identity=dict(case_id=case.id),
                            packet=dict(
                                messages=[
                                    dict(role="system", content=prompt.system),
                                    dict(role="user", content=prompt.user),
                                ],
                                seed=42,
                                max_tokens=384,
                            ),
                        )
                    )
                planning = run_grid(
                    directory=directory / "planning",
                    manifest=dict(
                        schema="potbot.planning-campaign/1",
                        model_id=model["id"],
                        revision=revision,
                        suites=[suite.identity for suite in suites],
                    ),
                    cells=planning_cells,
                    served_alias=alias,
                    generate=generate,
                    should_stop=stopping,
                    progress=progress("decisions"),
                )
                row["decisions"] = len(planning["observations"])
                row["planning_status"] = (
                    "completed" if planning["complete"] else "requires_reconciliation"
                )
                by_id = {case.id: case for case in cases}
                save_json(
                    directory / "planning/summary.json",
                    dict(
                        complete=planning["complete"],
                        observations=len(planning["observations"]),
                        strict_correct=sum(
                            rubric_score(by_id[item["case_id"]], item["raw"])
                            for item in planning["observations"]
                        ),
                        blocked_cells=planning["blocked_cells"],
                    ),
                )
            row["phase"] = "full_replays"
            publish()
            episode_cells: list[
                tuple[
                    dict[str, Any],
                    dict[str, Any],
                    int,
                    Callable[..., BenchmarkSession] | None,
                    dict[str, Any],
                ]
            ] = (
                [
                    (catalog, case, trial, None, corpus)
                    for catalog in catalogs
                    for case in catalog["cases"]
                    for trial in range(1, 4)
                ]
                if not model.get("legacy_component")
                else []
            )
            episode_cells += [
                (
                    catalog,
                    case,
                    1,
                    workflow_session if case["case_id"].startswith("W") else python_app_session,
                    worlds if case["case_id"].startswith("W") else {},
                )
                for catalog in extended
                for case in catalog["cases"]
            ]
            random.Random(42).shuffle(episode_cells)
            ordering = random.Random(20261124)
            episode_holds = []
            for catalog, episode_case, trial, factory, selected_corpus in episode_cells:
                interfaces = ["raw", "guided"]
                ordering.shuffle(interfaces)
                for interface in interfaces:
                    if stopping():
                        raise CheckpointRequested
                    target = directory / f"{episode_case['case_id']}-{trial}-{interface}"
                    row["active_case"] = dict(
                        case=episode_case["case_id"], trial=trial, interface=interface
                    )
                    publish()
                    if (target / "result.json").exists() and (target / "cleanup.json").exists():
                        verify_episode(
                            target, model["id"], episode_case["case_id"], trial, interface
                        )
                        row["episodes"] += 1
                        continue
                    if target.exists():
                        episode_holds.append(str(target))
                        continue
                    run_episode(
                        row=episode_case,
                        catalog=catalog,
                        corpus=selected_corpus,
                        directory=target,
                        model_id=model["id"],
                        revision=revision,
                        interface=interface,
                        trial=trial,
                        generate=lambda messages, seed: generate(
                            dict(
                                messages=messages,
                                seed=seed,
                                max_tokens=512,
                                response_format={"type": "json_object"},
                            )
                        ),
                        session_factory=factory,
                    )
                    verify_episode(target, model["id"], episode_case["case_id"], trial, interface)
                    row["episodes"] += 1
                    publish()
                    if row["episodes"] % 4 == 0:
                        print(
                            f"{model['name']}: {row['episodes']}/{expected_episodes} execution episodes retained",
                            flush=True,
                        )
            row["episode_holds"] = episode_holds
            complete = (
                row["episodes"] == expected_episodes
                and row["steering_decisions"] == 192
                and steering["complete"]
                and judging["complete"]
                and not episode_holds
                and (model.get("legacy_component") or row.get("planning_status") == "completed")
            )
            row["phase"] = "completed" if complete else "requires_reconciliation"
        except CheckpointRequested:
            row["phase"] = "checkpointed"
            state["status"] = "checkpointed"
            publish()
            return 130
        except Exception as error:
            row.update(
                phase="infrastructure_hold", error_type=type(error).__name__, error=str(error)
            )
            state["holds"].append(
                dict(model=model["id"], error_type=type(error).__name__, error=str(error))
            )
            save_json(logs / (model["id"] + "-failure.json"), dict(row))
            print(json.dumps(row), flush=True)
        finally:
            if server is not None:
                shutdown = server.close()
                save_json(logs / (model["id"] + "-shutdown.json"), shutdown)
                if not shutdown["exit_verified"]:
                    raise StateMismatchError("Model process exit was not verified")
                save_json(directory / "runtime-shutdown.json", shutdown)
            if row["phase"] == "completed":
                commit_completion(directory, model, plan_hash, row)
            if runtime_cleanup is not None:
                runtime_cleanup(model, overrides)
            publish()
    complete = len(state["models"]) == len(plan["models"]) and all(
        row["phase"] == "completed" for row in state["models"]
    )
    state["retained"] = dict(
        episodes=1632 + sum(row["episodes"] for row in state["models"]),
        decisions=672 + sum(row["decisions"] for row in state["models"]),
        steering=sum(row["steering_decisions"] for row in state["models"]),
        judging=sum(row["judge_observations"] for row in state["models"]),
    )
    if complete and state["retained"] != plan["totals"]:
        raise StateMismatchError("Campaign totals differ from the pinned coverage plan")
    state.update(
        status="completed" if complete else "completed_with_infrastructure_holds",
        finished_at=time.time(),
    )
    publish()
    return 0 if complete else 2


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--check-specialist-inputs", action="store_true")
    args = parser.parse_args(argv)
    if args.check_specialist_inputs:
        if args.run_id is not None:
            parser.error("offline input check does not accept a run ID")
        print(json.dumps(inspect_specialist_inputs(args.plan), sort_keys=True))
        return 0
    if args.run_id is None:
        parser.error("--run-id is required for execution")
    return campaign(args.plan, args.run_id)


if __name__ == "__main__":
    raise SystemExit(main())
