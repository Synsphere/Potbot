"""Explicit native-provider and loopback-only model adapters for role benchmarks.

Hosted calls require the normal Potbot disclosure/rate policy. Loopback models
can be served by Ollama, llama.cpp, LM Studio or a separately configured gateway.
No model is downloaded and no personal ChatGPT/Claude account is implicitly used.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import uuid4

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.evaluation.agentic_ollama_measurements import OLLAMA_BACKEND
from potbot.evaluation.agentic_qwen import QwenAtomicPrompt
from potbot.evaluation.checked_synthesis_bench import (
    CHECKED_TRANSPORT,
    CheckedPrompt,
    QwenWorkflowPrompt,
)
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers import (
    HostedProviderClient,
    ProviderCompleted,
    ProviderRequest,
    ProviderSelection,
    ProviderTextDelta,
)
from potbot.service_credentials import ServiceCredentials

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
    from potbot.models.prompt_compiler import CompiledPrompt


def _validate_loopback_url(value: str, expected_path: str) -> str:
    if not isinstance(value, str) or len(value) > 255:
        raise InvalidInputError("loopback endpoint is invalid")
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        local = host == "localhost" or (host is not None and ip_address(host).is_loopback)
        valid = (
            parsed.scheme == "http"
            and local
            and parsed.port is not None
            and 1 <= parsed.port <= 65535
            and parsed.path == expected_path
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise InvalidInputError("benchmark endpoint must use its exact explicit HTTP loopback path")
    return value


def validate_loopback_url(value: str) -> str:
    return _validate_loopback_url(value, "/v1")


def validate_ollama_url(value: str) -> str:
    return _validate_loopback_url(value, "/api")


class BenchmarkTransport:
    """One model call without automatic retries, credential disclosure or URL overrides."""

    def __init__(
        self,
        *,
        policy: HostedPolicy | None = None,
        credentials: ServiceCredentials | None = None,
        local_key: str = "local-only",
        client_factory: Callable[..., Any] = HostedProviderClient,
        http_client: Any = None,
        measure_process_memory: bool = False,
    ) -> None:
        self.policy = policy
        self.credentials = credentials
        self.local_key = local_key
        self.client_factory = client_factory
        self.http_client = http_client
        self.measure_process_memory = measure_process_memory
        self.execution_blocked = False

    def request(self, target: ModelTarget, prompt: CompiledPrompt) -> Generation:
        from potbot.evaluation.agentic_model_bench import Generation
        from potbot.models.placement_runtime import require_raw_local_allowed

        if target.backend in ("loopback_ollama_v1", "loopback_openai"):
            require_raw_local_allowed()
        if isinstance(prompt, CheckedPrompt) and target.backend != "loopback_openai":
            raise InvalidInputError("Checked benchmark requests require the local schema transport")
        if (
            isinstance(prompt, (QwenAtomicPrompt, QwenWorkflowPrompt))
            and target.backend != OLLAMA_BACKEND
        ):
            raise InvalidInputError("Qwen prompts require the native Ollama transport")
        if target.backend == "deterministic":
            from potbot.evaluation.agentic_reference import generate_reference

            return generate_reference(target, prompt)
        if target.backend == "loopback_ollama_v1":
            from potbot.evaluation.agentic_ollama_transport import generate_ollama

            return generate_ollama(
                target, prompt, self.http_client, measure_process_memory=self.measure_process_memory
            )
        if target.backend == "hosted":
            if self.policy is None or self.credentials is None:
                raise ScopeDeniedError("hosted benchmark requires an explicit policy and vault")
            assert target.provider is not None
            from potbot.evaluation.hosted_benchmark_roster import verify_benchmark_roster_policy

            verify_benchmark_roster_policy((target,), self.policy)
            rule = self.policy.rule(target.provider, target.model)
            from potbot.evaluation.agentic_openai_profile import profile_for_target

            profile = profile_for_target(target)
            if profile is not None and rule.protocol not in (None, "responses"):
                raise ScopeDeniedError("The versioned OpenAI benchmark requires Responses")
            request = ProviderRequest(
                selection=ProviderSelection(target.provider, target.model, rule.protocol),
                prompt=prompt.user,
                system=prompt.system,
                max_output_tokens=target.max_output_tokens,
                timeout_seconds=90,
                response_format="text",
                reasoning_effort=profile["reasoning_effort"] if profile else None,
                temperature=profile["temperature"] if profile else None,
            )
            self.policy.authorize(request)
            client = self.client_factory(
                self.credentials.resolve,
                authorize=self.policy.authorize,
                **self.policy.transport_options(),
            )
            completed: ProviderCompleted | None = None
            pieces = []
            started = time.monotonic()
            try:
                for event in client.stream(request, uuid4()):
                    if isinstance(event, ProviderTextDelta):
                        pieces.append(event.text)
                    if isinstance(event, ProviderCompleted):
                        completed = event
            except Exception:
                if profile is not None:
                    self.execution_blocked = True
                raise
            finally:
                client.close()
            permitted = {"stop", "length"} if profile is not None else {"stop"}
            if completed is None or completed.finish_reason not in permitted:
                if profile is not None:
                    self.execution_blocked = True
                raise InvalidInputError("provider output is incomplete, usage unresolved")
            usage = completed.usage
            charged = (
                rule.charge(
                    usage.input_tokens, usage.output_tokens, total_tokens=usage.total_tokens
                )
                if usage is not None
                else None
            )
            return Generation(
                text="".join(pieces),
                elapsed_ms=round((time.monotonic() - started) * 1000),
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                billed_microunits=charged,
                returned_model=completed.model,
                origin="openai-cheap-v1-" + completed.finish_reason if profile else "measured",
                finish_reason=completed.finish_reason,
            )
        assert target.base_url is not None
        base = validate_loopback_url(target.base_url)
        import httpx

        data = {
            "model": target.model,
            "messages": [
                {"role": "system", "content": prompt.system},
                {"role": "user", "content": prompt.user},
            ],
            "max_tokens": target.max_output_tokens,
            "stream": False,
        }
        if isinstance(prompt, CheckedPrompt):
            data.update(
                temperature=0,
                seed=42,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": prompt.output_spec.name,
                        "strict": True,
                        "schema": prompt.output_spec.schema(),
                    },
                },
            )
        started = time.monotonic()
        own_client = self.http_client is None
        client = self.http_client or httpx.Client(
            timeout=httpx.Timeout(90.0, connect=5.0),
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=1),
        )
        try:
            with client.stream(
                "POST",
                base + "/chat/completions",
                headers={"Authorization": "Bearer " + self.local_key},
                json=data,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise InvalidInputError("loopback model returned non-success status")
                chunks = []
                total = 0
                for part in response.iter_bytes():
                    total += len(part)
                    if total > 131072:
                        raise InvalidInputError("loopback model output exceeds the benchmark bound")
                    chunks.append(part)
            body = json.loads(b"".join(chunks))
        finally:
            if own_client:
                client.close()
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("choices"), list)
            or len(body["choices"]) != 1
        ):
            raise InvalidInputError("invalid loopback completion document")
        choice = body["choices"][0]
        if isinstance(prompt, CheckedPrompt) and (
            not isinstance(choice, dict)
            or choice.get("finish_reason") != "stop"
            or not isinstance(choice.get("message"), dict)
            or choice["message"].get("role") != "assistant"
            or choice["message"].get("refusal")
            or not isinstance(body.get("model"), str)
        ):
            raise InvalidInputError("Checked comparison needs an identified, finished reply")
        result = choice.get("message", {}).get("content")
        if not isinstance(result, str):
            raise InvalidInputError("non-text local response is unavailable")
        local_usage = body.get("usage") or {}
        return Generation(
            result,
            round((time.monotonic() - started) * 1000),
            local_usage.get("prompt_tokens")
            if type(local_usage.get("prompt_tokens")) is int
            else None,
            local_usage.get("completion_tokens")
            if type(local_usage.get("completion_tokens")) is int
            else None,
            billed_microunits=None,
            returned_model=body.get("model"),
            origin=CHECKED_TRANSPORT if isinstance(prompt, CheckedPrompt) else "measured",
            finish_reason=choice.get("finish_reason") if isinstance(choice, dict) else None,
        )
