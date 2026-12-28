"""Versioned, bounded opt-in Ollama benchmark transport; no production RPC route.

The v1 profile is immutable. A changed generation policy requires another
profile or a named variant and a separately frozen experiment.
Server manifest/residency checks are declarations, not weight attestation.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json
from potbot.evaluation.agentic_ollama_measurements import (
    OLLAMA_BACKEND,
    capture_ollama_deployment,
)
from potbot.evaluation.agentic_ollama_process import (
    finish_ollama_process_memory,
    snapshot_ollama_process,
)
from potbot.evaluation.agentic_qwen import (
    QWEN_ATOMIC_VARIANT,
    QWEN_WORKFLOW_REVIEW_PREPARED,
    QWEN_WORKFLOW_REVIEW_VARIANT,
    QwenAtomicPrompt,
    qwen_atomic_profile,
    validate_qwen_target,
)
from potbot.evaluation.checked_synthesis_bench import (
    QWEN_LEGACY_WORKFLOW_ARMS,
    QWEN_WORKFLOW_ARMS,
    QwenWorkflowPrompt,
)
from potbot.models.providers.contracts import (
    OLLAMA_CPU_PROVIDER,
    ProviderRequest,
    ProviderSelection,
)
from potbot.models.providers.ollama_cpu import (
    CPU_OPTIONS,
    DEFAULT_SEED,
    DEFAULT_TEMPERATURE,
    GENERATION_SETTINGS,
    ollama_cpu_chat_body,
    parse_ollama_cpu_completion,
)
from potbot.models.qwen_workflow import QWEN_WORKFLOW_VARIANT

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
    from potbot.models.prompt_compiler import CompiledPrompt

BACKEND = OLLAMA_BACKEND


def transport_profile(
    *,
    qwen_atomic: bool = False,
    qwen_workflow: bool = False,
    qwen_workflow_review: bool = False,
    qwen_workflow_review_prepared: bool = False,
    cpu_only: bool = False,
) -> dict[str, Any]:
    """Fresh detached identity; imports and plan preparation never contact a model."""
    profile: dict[str, Any] = {
        "schema": "potbot.ollama-benchmark/1",
        "think": False,
        "temperature": 0,
        "seed": 42,
        "num_ctx": 4096,
        "keep_alive": "2m",
        "stream": False,
        "timeout_seconds": 90,
        "max_response_bytes": 131072,
        "force_response_schema": False,
        "automatic_retry": False,
        "manifest_before_and_residency_after": True,
    }
    if cpu_only:
        profile.update(
            schema="potbot.ollama-benchmark/2-explicit-cpu",
            num_gpu=0,
            num_thread=2,
            verify_zero_vram=True,
        )
    if qwen_atomic:
        profile["variant_override"] = qwen_atomic_profile()
    if qwen_workflow or qwen_workflow_review or qwen_workflow_review_prepared:
        review_arms = [
            variant
            for enabled, variant in (
                (qwen_workflow_review, QWEN_WORKFLOW_REVIEW_VARIANT),
                (qwen_workflow_review_prepared, QWEN_WORKFLOW_REVIEW_PREPARED),
            )
            if enabled
        ]
        profile["workflow_profile"] = {
            "variant": review_arms[-1] if review_arms else QWEN_WORKFLOW_VARIANT,
            "arms": review_arms or list(QWEN_LEGACY_WORKFLOW_ARMS),
            **GENERATION_SETTINGS,
            "options": {**CPU_OPTIONS, "temperature": DEFAULT_TEMPERATURE, "seed": DEFAULT_SEED},
            "response_schema": "compiled_workflow_contract",
        }
    return profile


def matrix_transport_profile(variants: Sequence[str]) -> dict[str, Any]:
    """Use the same transport identity when freezing plans and retaining reports."""
    return transport_profile(
        qwen_atomic=QWEN_ATOMIC_VARIANT in variants,
        qwen_workflow=bool(set(QWEN_WORKFLOW_ARMS).intersection(variants)),
        qwen_workflow_review=QWEN_WORKFLOW_REVIEW_VARIANT in variants,
        qwen_workflow_review_prepared=QWEN_WORKFLOW_REVIEW_PREPARED in variants,
    )


def expected_manifest(revision: str) -> str:
    if not isinstance(revision, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", revision):
        raise InvalidInputError("Native Ollama benchmarks require a pinned source manifest")
    return revision.removeprefix("sha256:")


def _json(client: Any, method: str, url: str, deadline: float, payload: Any = None) -> Any:
    import httpx

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Ollama benchmark request exceeded its shared deadline")
    options = {"json": payload} if payload is not None else {}
    with client.stream(
        method,
        url,
        follow_redirects=False,
        timeout=httpx.Timeout(remaining, connect=min(5.0, remaining)),
        **options,
    ) as response:
        if response.status_code != 200:
            raise InvalidInputError("Ollama benchmark returned a non-success response")
        chunks, total = [], 0
        for chunk in response.iter_bytes(chunk_size=8192):
            total += len(chunk)
            if total > 131072 or time.monotonic() > deadline:
                raise InvalidInputError("Ollama benchmark response exceeded its bound")
            chunks.append(chunk)

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            if key in result:
                raise InvalidInputError("Duplicate Ollama response field")
            result[key] = value
        return result

    value = json.loads(b"".join(chunks).decode("utf-8"), object_pairs_hook=pairs)
    canonical_json(value)  # Reject nonfinite values without coercion.
    return value


def generate_ollama(
    target: ModelTarget,
    prompt: CompiledPrompt,
    http_client: Any = None,
    *,
    measure_process_memory: bool = False,
    cpu_only: bool = False,
) -> Generation:
    import httpx

    from potbot.models.placement_runtime import require_raw_local_allowed

    require_raw_local_allowed()

    from potbot.evaluation.agentic_model_bench import (
        Generation,
        IntegerRepairPrompt,
        SelectorPrompt,
    )
    from potbot.evaluation.agentic_model_transport import validate_ollama_url

    if target.backend != BACKEND or target.base_url is None:
        raise InvalidInputError("Not a versioned native Ollama benchmark target")
    base, digest = validate_ollama_url(target.base_url), expected_manifest(target.revision)
    profile = transport_profile(cpu_only=cpu_only)
    format_fields: dict[str, Any] = {}
    if isinstance(prompt, IntegerRepairPrompt):
        if prompt.model != target.model or "coding" not in target.roles:
            raise InvalidInputError("Integer repair prompt differs from its target")
        format_fields["format"] = prompt.response_schema()
    if isinstance(prompt, SelectorPrompt):
        if prompt.model != target.model or "triage" not in target.roles:
            raise InvalidInputError("Selector prompt differs from its target")
        format_fields["format"] = prompt.response_schema()
    if isinstance(prompt, QwenAtomicPrompt):
        validate_qwen_target(target)
        if prompt.model != target.model:
            raise InvalidInputError("Qwen atomic prompt differs from its target model")
        schema = prompt.response_schema()
        if schema is not None:
            format_fields["format"] = schema
    workflow_request = None
    if isinstance(prompt, QwenWorkflowPrompt):
        if prompt.model != target.model:
            raise InvalidInputError("Qwen workflow prompt differs from its target model")
        workflow_request = ProviderRequest(
            ProviderSelection(OLLAMA_CPU_PROVIDER, target.model),
            prompt=prompt.user,
            system=prompt.system,
            max_output_tokens=target.max_output_tokens,
            response_format="json_schema",
            output_spec=prompt.output_spec,
            ollama_manifest_sha256=digest,
        )
        body = ollama_cpu_chat_body(workflow_request)
    else:
        body = {
            "model": target.model,
            "messages": [
                {"role": "system", "content": prompt.system},
                {"role": "user", "content": prompt.user},
            ],
            "stream": False,
            "think": False,
            "keep_alive": profile["keep_alive"],
            **format_fields,
            "options": {
                "temperature": profile["temperature"],
                "seed": profile["seed"],
                "num_ctx": profile["num_ctx"],
                "num_predict": target.max_output_tokens,
            },
        }
    if cpu_only:
        body["options"].update(num_gpu=0, num_thread=2)
    listener = snapshot_ollama_process(base) if measure_process_memory else None
    started = time.monotonic()
    deadline = started + profile["timeout_seconds"]
    own_client = http_client is None
    client = http_client or httpx.Client(
        follow_redirects=False, trust_env=False, limits=httpx.Limits(max_connections=1)
    )
    try:
        tags = _json(client, "GET", base + "/tags", deadline)
        records = tags.get("models") if isinstance(tags, dict) else None
        matched = (
            [row for row in records if isinstance(row, dict) and row.get("name") == target.model]
            if isinstance(records, list)
            else []
        )
        if len(matched) != 1 or matched[0].get("digest") != digest:
            raise InvalidInputError("Installed Ollama manifest differs from the frozen target")
        if cpu_only:
            before = _json(client, "GET", base + "/ps", deadline)
            current = before.get("models") if isinstance(before, dict) else None
            if not isinstance(current, list) or any(
                not isinstance(r, dict)
                or r.get("name") != target.model
                or r.get("digest") != digest
                or type(r.get("size_vram")) is not int
                or r["size_vram"] != 0
                for r in current
            ):
                raise InvalidInputError("Explicit CPU runner has foreign or GPU residency")
        reply = _json(client, "POST", base + "/chat", deadline, body)
        message = reply.get("message") if isinstance(reply, dict) else None
        if (
            not isinstance(reply, dict)
            or reply.get("done") is not True
            or reply.get("done_reason") not in {"stop", "length"}
            or not isinstance(message, dict)
            or message.get("role") != "assistant"
            or not isinstance(message.get("content"), str)
            or message.get("thinking") not in (None, "")
            or not isinstance(reply.get("model"), str)
            or any(
                type(reply.get(k)) is not int or reply[k] < 0
                for k in ("prompt_eval_count", "eval_count")
            )
        ):
            raise InvalidInputError("Ollama completion is unresolved or violates its profile")
        # A returned model mismatch must reach the ordinary runner's stop fence.
        if cpu_only and reply["model"] != target.model:
            raise InvalidInputError("Explicit CPU returned a different model")
        deployment = None
        completed_at = time.monotonic()
        if reply["model"] == target.model:
            if workflow_request is not None:
                parse_ollama_cpu_completion(workflow_request, reply)
            resident = _json(client, "GET", base + "/ps", deadline)
            rows = resident.get("models") if isinstance(resident, dict) else None
            loaded = (
                [row for row in rows if isinstance(row, dict) and row.get("name") == target.model]
                if isinstance(rows, list)
                else []
            )
            if len(loaded) != 1 or loaded[0].get("digest") != digest:
                raise InvalidInputError("Loaded Ollama manifest differs from the frozen target")
            if cpu_only and (
                not isinstance(rows, list)
                or len(rows) != 1
                or type(loaded[0].get("size_vram")) is not int
                or loaded[0]["size_vram"] != 0
            ):
                raise InvalidInputError("Explicit CPU zero-VRAM residency could not be verified")
            if workflow_request is not None and (
                type(loaded[0].get("size_vram")) is not int or loaded[0]["size_vram"] != 0
            ):
                raise InvalidInputError("Qwen workflow benchmark requires CPU residency")
            completed_at = time.monotonic()
            process_memory = (
                finish_ollama_process_memory(base, digest, listener)
                if listener is not None and isinstance(rows, list) and len(rows) == 1
                else None
            )
            deployment = capture_ollama_deployment(
                target.revision, reply, loaded[0], process_memory=process_memory
            )
        return Generation(
            message["content"],
            round((completed_at - started) * 1000),
            reply["prompt_eval_count"],
            reply["eval_count"],
            None,
            reply["model"],
            ("ollama-native-cpu-v2-" if cpu_only else "ollama-native-v1-") + reply["done_reason"],
            ollama_deployment=deployment,
            finish_reason=reply["done_reason"],
        )
    finally:
        if own_client:
            client.close()
