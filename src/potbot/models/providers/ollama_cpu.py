"""Pinned generation through a reviewed loopback Ollama listener."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import InvalidInputError
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.providers.contracts import (
    ProviderAPIError,
    ProviderCompleted,
    ProviderEvent,
    ProviderRequest,
    ProviderTextDelta,
    ProviderUsage,
)
from potbot.models.providers.protocols import parse_json
from potbot.models.tokenizer_budget import gptoss_text_upper_bound, is_reviewed_gptoss
from potbot.queue_telemetry import observe_cpu

if TYPE_CHECKING:
    import httpx

CONTEXT_TOKENS = 8192
REGISTRY_SECONDS = 40
REGISTRY_ATTEMPT_SECONDS = 18
# Ollama reads model metadata before its runner's stall timer starts.
MODEL_LOAD_SECONDS = 780
CPU_OPTIONS = {"num_ctx": CONTEXT_TOKENS, "num_gpu": 0, "num_thread": 1}
GENERATION_SETTINGS = {"stream": False, "think": False, "keep_alive": "1m"}
DEFAULT_TEMPERATURE = 0.0
DEFAULT_SEED = 0


def _json(
    client: httpx.Client,
    method: str,
    path: str,
    deadline: float,
    cancelled: Callable[[], bool],
    *,
    maximum: int,
    dispatched: bool,
    data: dict[str, Any] | None = None,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
) -> dict[str, Any]:
    import httpx

    def remaining() -> float:
        if cancelled():
            raise ProviderAPIError("cancelled", dispatched=dispatched)
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise ProviderAPIError("deadline_exceeded", dispatched=dispatched)
        return seconds

    timeout = remaining()
    try:
        with client.stream(
            method,
            runner.origin + path,
            json=data,
            headers={"Accept": "application/json"},
            follow_redirects=False,
            timeout=httpx.Timeout(timeout, connect=min(2, timeout)),
        ) as response:
            remaining()
            if response.status_code != 200:
                raise ProviderAPIError(
                    "local_model_http_error",
                    dispatched=dispatched,
                    status_code=response.status_code,
                )
            body = bytearray()
            for chunk in response.iter_bytes():
                remaining()
                body.extend(chunk)
                if len(body) > maximum:
                    raise ProviderAPIError("provider_response_too_large", dispatched=dispatched)
            remaining()
    except httpx.TimeoutException:
        raise ProviderAPIError("provider_timeout", dispatched=dispatched) from None
    except httpx.HTTPError:
        raise ProviderAPIError("provider_connection_error", dispatched=dispatched) from None
    try:
        return parse_json(bytes(body))
    except ProviderAPIError:
        raise ProviderAPIError("invalid_provider_json", dispatched=dispatched) from None


def _selection(
    client: httpx.Client,
    request: ProviderRequest,
    path: str,
    deadline: float,
    cancelled: Callable[[], bool],
    *,
    dispatched: bool = False,
    allow_unloaded: bool = False,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
) -> dict[str, Any] | None:
    # A freshly supervised CPU server can take several seconds to bind.
    # Only extend read-only registry connection retries, never generation.
    for attempt in range(24):
        try:
            inventory = _json(
                client,
                "GET",
                path,
                min(deadline, time.monotonic() + REGISTRY_ATTEMPT_SECONDS),
                cancelled,
                maximum=256 * 1024,
                dispatched=dispatched,
                runner=runner,
            )
            break
        except ProviderAPIError as error:
            retryable = error.provider_error_code in {
                "provider_timeout",
                "provider_connection_error",
                "deadline_exceeded",
            } or error.status_code in {429, 500, 502, 503, 504}
            remaining = deadline - time.monotonic()
            starting = (
                path == "/api/tags" and error.provider_error_code == "provider_connection_error"
            )
            if not retryable or attempt >= (23 if starting else 2) or remaining <= 0:
                raise
            delay = min(2.0, 0.2 * (attempt + 1)) if starting else 0.2
            time.sleep(min(delay, remaining))

    available = inventory.get("models")
    if not isinstance(available, list):
        raise ProviderAPIError("invalid_local_model_inventory", dispatched=dispatched)
    selected = [
        entry
        for entry in available
        if isinstance(entry, dict) and entry.get("name") == request.selection.model
    ]
    if not selected and allow_unloaded:
        return None
    if (
        len(selected) != 1
        or not isinstance(selected[0].get("digest"), str)
        or selected[0]["digest"].removeprefix("sha256:") != request.ollama_manifest_sha256
        or selected[0].get("remote_host")
        or selected[0].get("remote_model")
        or re.search(r"[:/-]cloud(?:$|[-:])", request.selection.model.lower())
    ):
        raise ProviderAPIError("unverified_local_model_identity", dispatched=dispatched)
    if path == "/api/ps":
        vram = selected[0].get("size_vram")
        if type(vram) is not int or (vram != 0 if runner.device == "cpu" else vram <= 0):
            raise ProviderAPIError(f"unverified_{runner.device}_residency", dispatched=dispatched)
    return selected[0]


def check_ollama_model(
    client: httpx.Client,
    request: ProviderRequest,
    *,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
) -> None:
    """Qualify endpoint and manifest visibility without loading the model."""
    _selection(
        client,
        request,
        "/api/tags",
        time.monotonic() + REGISTRY_SECONDS,
        lambda: False,
        runner=runner,
    )


def _require_profile_residency(
    resident: dict[str, Any] | None, profile: LocalGenerationProfile | None, *, dispatched: bool
) -> None:
    if profile is None or profile.minimum_vram_fraction is None:
        return
    if (
        resident is None
        or type(resident.get("size")) is not int
        or resident["size"] <= 0
        or type(resident.get("size_vram")) is not int
        or not profile.minimum_vram_fraction * resident["size"]
        <= resident["size_vram"]
        <= resident["size"]
    ):
        raise ProviderAPIError("local_profile_residency_mismatch", dispatched=dispatched)


def _prepare_model(
    client: httpx.Client,
    request: ProviderRequest,
    cancelled: Callable[[], bool],
    before_load: Callable[[], None] | None = None,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
    profile: LocalGenerationProfile | None = None,
) -> bool:
    from potbot.models.placement_runtime import strict_required

    if strict_required():
        raise ProviderAPIError("managed_placement_broker_required", dispatched=False)
    _selection(
        client, request, "/api/tags", time.monotonic() + REGISTRY_SECONDS, cancelled, runner=runner
    )
    resident = _selection(
        client,
        request,
        "/api/ps",
        time.monotonic() + REGISTRY_SECONDS,
        cancelled,
        allow_unloaded=True,
        runner=runner,
    )
    if resident:
        _require_profile_residency(resident, profile, dispatched=False)
        if runner.device == "cpu":
            observe_cpu(request.ollama_manifest_sha256, load_ms=None)
        return True
    if runner.device == "gpu":
        # No loading or allocator eviction through autonomous routing.
        raise ProviderAPIError("gpu_model_not_preloaded", dispatched=False)
    if before_load is not None:
        before_load()
    load_start = time.monotonic()
    loaded = _json(
        client,
        "POST",
        "/api/chat",
        time.monotonic() + MODEL_LOAD_SECONDS,
        cancelled,
        maximum=8192,
        dispatched=False,
        runner=runner,
        data={
            "model": request.selection.model,
            "messages": [],
            "stream": False,
            "keep_alive": "5m",
            "options": _profile_options(runner, profile),
        },
    )
    message = loaded.get("message", {})
    if (
        loaded.get("model") != request.selection.model
        or loaded.get("done") is not True
        or loaded.get("done_reason") != "load"
        or loaded.get("eval_count", 0) != 0
        or loaded.get("prompt_eval_count", 0) != 0
        or not isinstance(message, dict)
        or message.get("content", "") != ""
    ):
        raise ProviderAPIError("invalid_local_model_load", dispatched=False)
    _selection(
        client, request, "/api/tags", time.monotonic() + REGISTRY_SECONDS, cancelled, runner=runner
    )
    _selection(
        client, request, "/api/ps", time.monotonic() + REGISTRY_SECONDS, cancelled, runner=runner
    )
    observe_cpu(
        request.ollama_manifest_sha256, load_ms=round((time.monotonic() - load_start) * 1000)
    )
    return False


def _profile_options(
    runner: LocalOllamaRunner, profile: LocalGenerationProfile | None
) -> dict[str, int]:
    if profile is None:
        return dict(CPU_OPTIONS if runner.device == "cpu" else {"num_ctx": CONTEXT_TOKENS})
    options = {"num_ctx": profile.context_tokens, "num_thread": profile.cpu_threads}
    if runner.device == "cpu":
        if profile.gpu_layers is not None:
            raise ProviderAPIError("local_profile_device_mismatch", dispatched=False)
        options["num_gpu"] = 0
    elif profile.gpu_layers is not None:
        options["num_gpu"] = profile.gpu_layers
    return options


def ollama_output_budget(
    system: str,
    prompt: str,
    profile: LocalGenerationProfile | None,
    *,
    model: str | None = None,
    manifest_sha256: str | None = None,
    plain_text: bool = False,
) -> int:
    """Conservative bound matching the wire validator; never modifies the prompt."""
    context = profile.context_tokens if profile else CONTEXT_TOKENS
    # Exact, reviewed two-message text template only. A different model digest,
    # schema, tokenizer/adapter, or unsupported text retains the byte bound.
    if (
        plain_text
        and profile is not None
        and profile.qualification_adapter == "gpt-oss-harmony-v1"
        and isinstance(profile.think, str)
        and is_reviewed_gptoss(model, manifest_sha256)
    ):
        input_upper = gptoss_text_upper_bound(system) + gptoss_text_upper_bound(prompt)
    else:
        input_upper = len(system.encode("utf-8")) + len(prompt.encode("utf-8"))
    return max(0, context - 512 - input_upper)


def ollama_cpu_chat_body(
    request: ProviderRequest,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
    profile: LocalGenerationProfile | None = None,
) -> dict[str, Any]:
    """Build the generation payload shared by the workflow and its benchmark."""
    # Keep the 512-token formatting reserve; use the reviewed model-specific
    # upper bound only for its exact, plain-text request contract.
    if request.max_output_tokens > ollama_output_budget(
        request.system,
        request.prompt,
        profile,
        model=request.selection.model,
        manifest_sha256=request.ollama_manifest_sha256,
        plain_text=request.response_format == "text" and request.response_schema is None,
    ):
        raise ProviderAPIError("local_model_context_limit", dispatched=False)
    messages = [{"role": "user", "content": request.prompt}]
    if request.system:
        messages.insert(0, {"role": "system", "content": request.system})
    sampling = {
        "temperature": DEFAULT_TEMPERATURE if request.temperature is None else request.temperature,
        "seed": DEFAULT_SEED if request.seed is None else request.seed,
    }
    if profile is not None:
        if (
            request.temperature not in (None, 0.0)
            or request.seed not in (None, profile.seed)
            or request.top_p is not None
        ):
            raise ProviderAPIError("local_profile_sampling_mismatch", dispatched=False)
        sampling = {"temperature": 0.0, "seed": profile.seed}
    elif request.top_p is not None:
        sampling["top_p"] = request.top_p
    body: dict[str, Any] = {
        "model": request.selection.model,
        "messages": messages,
        **GENERATION_SETTINGS,
        **({"think": profile.think, "keep_alive": "60s"} if profile is not None else {}),
        "options": {
            **sampling,
            **_profile_options(runner, profile),
            "num_predict": request.max_output_tokens,
        },
    }
    if request.response_schema is not None:
        body["format"] = request.response_schema["schema"]
    elif request.response_format == "json_object":
        body["format"] = "json"
    return body


def parse_ollama_cpu_completion(
    request: ProviderRequest,
    result: dict[str, Any],
    profile: LocalGenerationProfile | None = None,
) -> tuple[str, str, ProviderUsage]:
    """Use the same completion bounds for the workflow and its benchmark."""
    message = result.get("message")
    reason = result.get("done_reason")
    prompt_tokens, output_tokens = result.get("prompt_eval_count"), result.get("eval_count")
    if (
        result.get("model") != request.selection.model
        or result.get("done") is not True
        or reason not in ("stop", "length")
        or not isinstance(message, dict)
        or message.get("role") != "assistant"
        or (
            message.get("thinking") not in (None, "")
            and (
                profile is None or not profile.think or not isinstance(message.get("thinking"), str)
            )
        )
        or not isinstance(text := message.get("content"), str)
        or type(prompt_tokens) is not int
        or type(output_tokens) is not int
        or not 0 < prompt_tokens < (profile.context_tokens if profile else CONTEXT_TOKENS)
        or not 0 <= output_tokens <= request.max_output_tokens
        or (output_tokens == 0 and bool(text))
    ):
        raise ProviderAPIError("invalid_provider_response", dispatched=True)
    try:
        if len(text.encode("utf-8")) > request.max_response_bytes:
            raise ProviderAPIError("provider_output_limit", dispatched=True)
        usage = ProviderUsage(prompt_tokens, output_tokens, prompt_tokens + output_tokens)
    except (InvalidInputError, UnicodeError):
        raise ProviderAPIError("invalid_provider_usage", dispatched=True) from None
    return text, reason, usage


def ollama_cpu_events(
    client: httpx.Client,
    request: ProviderRequest,
    cancelled: Callable[[], bool],
    *,
    before_dispatch: Callable[[], None] | None = None,
    before_load: Callable[[], None] | None = None,
    on_deployment: Callable[[dict[str, Any], bool], None] | None = None,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
    profile: LocalGenerationProfile | None = None,
) -> Iterator[ProviderEvent]:
    body = ollama_cpu_chat_body(request, runner, profile)
    preloaded = _prepare_model(client, request, cancelled, before_load, runner, profile)
    if cancelled():
        raise ProviderAPIError("cancelled", dispatched=False)
    if before_dispatch is not None:
        before_dispatch()
    deadline = time.monotonic() + request.timeout_seconds
    result = _json(
        client,
        "POST",
        "/api/chat",
        deadline,
        cancelled,
        maximum=request.max_response_bytes * 4 + 65536,
        dispatched=True,
        data=body,
        runner=runner,
    )
    text, reason, usage = parse_ollama_cpu_completion(request, result, profile)
    resident = _selection(
        client, request, "/api/ps", deadline, cancelled, dispatched=True, runner=runner
    )
    _require_profile_residency(resident, profile, dispatched=True)
    if on_deployment is not None and resident is not None:
        from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment

        sample = capture_ollama_deployment(
            "sha256:" + resident["digest"].removeprefix("sha256:"), result, resident
        )
        if sample is not None:
            on_deployment(sample.to_dict(), preloaded)
    if text:
        yield ProviderTextDelta(text)
    yield ProviderCompleted(reason, usage, request.selection.model)
