"""OpenAI wire-shape adapter over Potbot's existing hosted model transports.

This endpoint is an explicitly policy-gated interactive transport, not the
budgeted task/lease API. The synthetic ``potbot`` model performs a bounded
proposal/critique/synthesis pass. It does not claim to activate the unfinished
Phase-7 durable autonomous solve controller or publish private reasoning traces.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from potbot.api.observability import EventLogger
from potbot.controller.home_creator_route import (
    HomeCreatorRoute,
    supplied_fact_from_home,
)
from potbot.controller.reasoning_fork_registry import LiveFork
from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    InvalidInputError,
    OperationCancelledError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.model_specialization import (
    MODEL_ROLES,
    NODE_SPECIALIZATION,
    virtual_model,
    virtual_role,
)
from potbot.memory.embedding_profile import QWEN_MODEL
from potbot.models.compatible_services import is_compatible_provider
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.native_results import strict_object
from potbot.models.providers import (
    HostedProviderClient,
    ProviderAPIError,
    ProviderCompleted,
    ProviderRequest,
    ProviderSelection,
    ProviderTextDelta,
)
from potbot.models.providers.contracts import is_known_non_text_model
from potbot.service_credentials import ServiceCredentials
from potbot.vibeflow import notify_event, publish_result

if TYPE_CHECKING:
    from potbot.evaluation.routing_evidence import Candidate
    from potbot.models.leased_generation import ManagedGenerationParticipant
    from potbot.models.placement_coordinator import PlacementSpec


class CompatibilityError(Exception):
    def __init__(self, message: str, *, status: int = 400, code: str = "invalid_request_error"):
        self.message, self.status, self.code = message, status, code
        super().__init__(message)


def error_document(error: CompatibilityError) -> dict[str, Any]:
    return {
        "error": {
            "message": error.message,
            "type": error.code,
            "param": None,
            "code": error.code,
        }
    }


def _positive(value: object, name: str, default: int, maximum: int) -> int:
    if value is None:
        return default
    if type(value) is not int or not 1 <= value <= maximum:
        raise CompatibilityError(f"{name} must be an integer between 1 and {maximum}.")
    return value


def _text_parts(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(
        isinstance(part, dict)
        and part.get("type") in {"text", "input_text", "output_text"}
        and isinstance(part.get("text"), str)
        for part in value
    ):
        return "\n".join(part["text"] for part in value)
    raise CompatibilityError("Only text messages are supported by this compatibility endpoint.")


def _messages(value: object) -> tuple[str, str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 256:
        raise CompatibilityError("messages must be a nonempty bounded list.")
    system: list[str] = []
    dialogue: list[str] = []
    for message in value:
        if not isinstance(message, dict) or set(message) - {"role", "content", "name"}:
            raise CompatibilityError("Unsupported message fields.")
        role = message.get("role")
        if role not in {"system", "developer", "user", "assistant"}:
            raise CompatibilityError("Unsupported message role.")
        content = _text_parts(message.get("content"))
        if role in {"system", "developer"}:
            system.append(content)
        else:
            dialogue.append(f"{role.upper()}: {content}")
    if not dialogue:
        raise CompatibilityError("At least one user or assistant message is required.")
    instruction = "\n\n".join(system)
    prompt = "\n\n".join(dialogue)
    if len(prompt.encode()) > 262144 or len(instruction.encode()) > 65536:
        raise CompatibilityError("Conversation exceeds the supported text length.")
    return instruction, prompt


def parse_chat(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CompatibilityError("Request must be a JSON object.")
    allowed = {
        "model",
        "messages",
        "stream",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "top_p",
        "user",
        "stream_options",
        "potbot_task_id",
        "potbot_supplied_fact",
        "potbot_public_test_grant",
    }
    if set(value) - allowed:
        raise CompatibilityError("Unsupported chat-completion parameters.")
    model = value.get("model")
    if not isinstance(model, str) or not model or len(model) > 305:
        raise CompatibilityError("model must be a bounded string.")
    task_id = value.get("potbot_task_id")
    if task_id is not None:
        if model != "potbot" or not isinstance(task_id, str):
            raise CompatibilityError("potbot_task_id is only available for the potbot model.")
        try:
            identity = UUID(task_id)
            if str(identity) != task_id:
                raise ValueError
        except (ValueError, AttributeError):
            raise CompatibilityError("potbot_task_id must be a canonical task UUID.") from None
    system, prompt = _messages(value.get("messages"))
    supplied = value.get("potbot_supplied_fact")
    if "potbot_supplied_fact" in value:
        from potbot.domain.serialization import canonical_json

        if (
            model != "potbot"
            or type(supplied) is not dict
            or task_id is not None
            or system
            or prompt != "USER: State the requested supplied fact."
            or len(value["messages"]) != 1
            or value.get("temperature") is not None
            or value.get("top_p") is not None
        ):
            raise CompatibilityError(
                "Explicit supplied facts require a single independent Home turn."
            )
        try:
            if len(canonical_json(supplied).encode()) > 16384:
                raise CompatibilityError("Supplied facts exceed the supported bound.")
        except InvalidInputError:
            raise CompatibilityError("Supplied facts require finite JSON data.") from None
    public_test = value.get("potbot_public_test_grant")
    if "potbot_public_test_grant" in value:
        try:
            if (
                not isinstance(public_test, str)
                or str(UUID(public_test)) != public_test
                or model != "potbot"
                or system
                or task_id is not None
                or supplied is not None
                or len(value["messages"]) != 1
                or not prompt.startswith("USER: ")
                or value.get("temperature") is not None
                or value.get("top_p") is not None
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise CompatibilityError(
                "Public hosted Home test requires one exact prepared turn"
            ) from None
    stream = value.get("stream", False)
    if type(stream) is not bool:
        raise CompatibilityError("stream must be a boolean.")
    option = value.get("stream_options", {})
    if (
        not isinstance(option, dict)
        or set(option) - {"include_usage"}
        or type(option.get("include_usage", False)) is not bool
    ):
        raise CompatibilityError("Only stream_options.include_usage is supported.")
    if "max_tokens" in value and "max_completion_tokens" in value:
        raise CompatibilityError("Choose max_tokens or max_completion_tokens, not both.")
    for param, upper in (("temperature", 2.0), ("top_p", 1.0)):
        number = value.get(param)
        if number is not None and (type(number) not in {float, int} or not 0 <= number <= upper):
            raise CompatibilityError(f"{param} is outside the supported range.")
    if value.get("user") is not None and (
        not isinstance(value["user"], str) or len(value["user"]) > 128
    ):
        raise CompatibilityError("user must be a short string.")
    return {
        "model": model,
        "system": system,
        "prompt": prompt,
        "stream": stream,
        "max_output_tokens": _positive(
            value.get("max_completion_tokens", value.get("max_tokens")),
            "max_tokens",
            2048,
            8192,
        ),
        "temperature": value.get("temperature"),
        "top_p": value.get("top_p"),
        "include_usage": option.get("include_usage", False),
        "potbot_task_id": task_id,
        **({"potbot_public_test_grant": public_test} if public_test is not None else {}),
        **({"potbot_supplied_fact": supplied} if supplied is not None else {}),
    }


def parse_responses(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {
        "model",
        "input",
        "instructions",
        "stream",
        "max_output_tokens",
        "temperature",
        "top_p",
        "user",
        "potbot_task_id",
        "potbot_supplied_fact",
    }:
        raise CompatibilityError("Unsupported Responses API parameters.")
    instructions = value.get("instructions", "")
    if not isinstance(instructions, str):
        raise CompatibilityError("instructions must be text.")
    inp = value.get("input")
    messages = [{"role": "user", "content": inp}] if isinstance(inp, str) else inp
    if not isinstance(messages, list):
        raise CompatibilityError("input must be text or a list of text messages.")
    clean = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in {
            "user",
            "assistant",
            "system",
            "developer",
        }:
            raise CompatibilityError("Unsupported Responses API input message.")
        clean.append({"role": message["role"], "content": message.get("content")})
    if instructions:
        clean.insert(0, {"role": "system", "content": instructions})
    return parse_chat(
        {
            "model": value.get("model"),
            "messages": clean,
            "stream": value.get("stream", False),
            "max_tokens": value.get("max_output_tokens"),
            "temperature": value.get("temperature"),
            "top_p": value.get("top_p"),
            "user": value.get("user"),
            "potbot_task_id": value.get("potbot_task_id"),
            **(
                {"potbot_supplied_fact": value["potbot_supplied_fact"]}
                if "potbot_supplied_fact" in value
                else {}
            ),
        }
    )


def _usage(raw: dict[str, Any] | None) -> dict[str, int]:
    raw = raw or {}
    return {
        "prompt_tokens": int(raw.get("input_tokens", 0)),
        "completion_tokens": int(raw.get("output_tokens", 0)),
        "total_tokens": int(raw.get("total_tokens", 0)),
    }


@dataclass(frozen=True)
class FinalAnswer:
    text: str
    usage: dict[str, int]
    finish_reason: str
    provider: str
    invocations: int


class PublicHomeDispatch(Protocol):
    def preflight(self, context: WorkspaceContext, options: dict[str, Any]) -> None: ...
    def __call__(
        self,
        context: WorkspaceContext,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        operation_id: str,
        cancelled: Callable[[], bool] | None,
    ) -> FinalAnswer: ...


class OpenAICompatibility:
    """Policy-authenticated backend; provider client factory is injectable for tests."""

    def __init__(
        self,
        catalog: Callable[[WorkspaceContext], dict[str, Any]],
        policy: HostedPolicy,
        credentials: ServiceCredentials,
        *,
        log: EventLogger | None = None,
        select: Callable[[WorkspaceContext, str, str | None], list[Candidate]] | None = None,
        client_factory: Callable[..., Any] = HostedProviderClient,
        max_potbot_calls: int = 3,
        public_home_dispatch: PublicHomeDispatch | None = None,
        defer_interactive_publication: bool = False,
        specialized_routing: bool = False,
        embedding_encoder: Callable[[tuple[str, ...]], Any] | None = None,
        reasoning_investigator: ReasoningInvestigator | None = None,
        home_creator_route: HomeCreatorRoute | None = None,
        select_forks: Callable[[WorkspaceContext, str, str, dict[str, Any], int], list[LiveFork]]
        | None = None,
        managed_participant: ManagedGenerationParticipant | None = None,
        placement_spec_for: Callable[[str, str, str], PlacementSpec | None] | None = None,
        managed_candidates: Callable[[WorkspaceContext, str, str], Sequence[PlacementSpec]]
        | None = None,
    ) -> None:
        if not 1 <= max_potbot_calls <= 3:
            raise ValueError("potbot reasoning calls must be bounded")
        self.catalog, self.policy, self.credentials = catalog, policy, credentials
        self.select = select
        self.specialized_routing = specialized_routing and select is not None
        self.log = log or EventLogger()
        self.client_factory = client_factory
        self.max_potbot_calls = max_potbot_calls
        self.public_home_dispatch = public_home_dispatch
        self.defer_interactive_publication = defer_interactive_publication
        self.embedding_encoder = embedding_encoder
        self.reasoning_investigator = reasoning_investigator
        self.home_creator_route = home_creator_route
        self.select_forks = select_forks
        if (managed_participant is None) != (placement_spec_for is None) or (
            managed_candidates is not None and managed_participant is None
        ):
            raise InvalidInputError(
                "Managed routing requires explicit participant and node requirement resolver"
            )
        self.managed_participant = managed_participant
        self.placement_spec_for = placement_spec_for
        self.managed_candidates = managed_candidates

    @staticmethod
    def _embedding_installed() -> bool:
        from potbot.dependencies import MODEL_DIRECTORY, project_root
        from potbot.memory.local_encoder import MANIFEST, MODEL_FILES

        directory = project_root() / "models" / MODEL_DIRECTORY
        return (directory / MANIFEST).is_file() and all(
            (directory / filename).is_file() for filename in MODEL_FILES
        )

    def embeddings(self, context: WorkspaceContext, body: object, run_id: str) -> dict[str, Any]:
        # Recheck workspace credentials/membership through the standard catalogue.
        self.catalog(context)
        if not isinstance(body, dict) or set(body) - {
            "model",
            "input",
            "encoding_format",
            "user",
        }:
            raise CompatibilityError("Unsupported embedding parameters.")
        if body.get("model") != "local/" + QWEN_MODEL:
            raise CompatibilityError(
                "Embedding model is unavailable.", status=404, code="model_not_found"
            )
        if body.get("encoding_format", "float") != "float":
            raise CompatibilityError("Only float embedding format is supported.")
        inputs = body.get("input")
        if isinstance(inputs, str):
            inputs = [inputs]
        if (
            not isinstance(inputs, list)
            or not 1 <= len(inputs) <= 4
            or any(
                not isinstance(item, str) or not item.strip() or len(item.encode()) > 16384
                for item in inputs
            )
        ):
            raise CompatibilityError("Embedding inputs must contain 1 to 4 bounded text strings.")
        if self.embedding_encoder is None and not self._embedding_installed():
            raise CompatibilityError(
                "The pinned embedding model is not installed.",
                status=503,
                code="model_unavailable",
            )
        self.log.emit("embedding.start", run_id=run_id, model=body["model"], count=len(inputs))
        if self.embedding_encoder is not None:
            batch = self.embedding_encoder(tuple(inputs))
        else:
            from potbot.dependencies import MODEL_DIRECTORY, project_root
            from potbot.memory.local_encoder import QwenLocalEncoder

            model_dir = project_root() / "models" / MODEL_DIRECTORY
            batch = QwenLocalEncoder(model_dir).encode_supervised(
                tuple(inputs), "document", timeout_ms=60_000
            )
        result = {
            "object": "list",
            "model": body["model"],
            "data": [
                {"object": "embedding", "index": i, "embedding": list(vector)}
                for i, vector in enumerate(batch.vectors)
            ],
            "usage": {
                "prompt_tokens": batch.input_tokens,
                "total_tokens": batch.input_tokens,
            },
        }
        self.log.emit(
            "embedding.completed",
            run_id=run_id,
            model=body["model"],
            count=len(inputs),
            tokens=batch.input_tokens,
            elapsed_ms=batch.elapsed_ms,
        )
        return result

    def _eligible(self, context: WorkspaceContext) -> list[dict[str, Any]]:
        listing = self.catalog(context)
        return [
            model
            for model in listing.get("models", [])
            if model.get("generation_enabled")
            and model.get("text_generation") is not False
            and not is_known_non_text_model(model["model"])
        ]

    def models(self, context: WorkspaceContext) -> dict[str, Any]:
        entries = [{"id": "potbot", "object": "model", "created": 0, "owned_by": "potbot"}]
        if self.select is not None:
            entries.append(
                {
                    "id": "potbot-coding",
                    "object": "model",
                    "created": 0,
                    "owned_by": "potbot",
                }
            )
        if self.specialized_routing:
            entries.extend(
                {
                    "id": virtual_model(role),
                    "object": "model",
                    "created": 0,
                    "owned_by": "potbot",
                }
                for role in MODEL_ROLES
                if role not in {"reasoning", "coding"}
            )
        entries.extend(
            {
                "id": f"{record['provider']}/{record['model']}",
                "object": "model",
                "created": 0,
                "owned_by": record["provider"],
            }
            for record in self._eligible(context)
        )
        if self.embedding_encoder is not None or self._embedding_installed():
            entries.append(
                {
                    "id": "local/" + QWEN_MODEL,
                    "object": "model",
                    "created": 0,
                    "owned_by": "potbot",
                }
            )
        return {
            "object": "list",
            "data": sorted(entries, key=lambda entry: entry["id"]),
        }

    def model(self, context: WorkspaceContext, model_id: str) -> dict[str, Any]:
        for model in self.models(context)["data"]:
            if model["id"] == model_id:
                selected: dict[str, Any] = model
                return selected
        raise CompatibilityError(
            "The requested model is unavailable or disallowed.",
            status=404,
            code="model_not_found",
        )

    def _route(
        self, context: WorkspaceContext, model: str, query: str | None = None
    ) -> list[dict[str, Any]]:
        records = self._eligible(context)
        role = virtual_role(model)
        if self.specialized_routing and role is not None:
            return self._specialist_routes(context, role, query, records)
        if model == "potbot" or (model == "potbot-coding" and self.select is not None):
            role = "coding" if model == "potbot-coding" else "reasoning"
            choices = [r for r in records if role in r.get("roles", [])]
            if self.select is not None:
                # Recheck eligibility against the live catalogue. Never combine
                # a local answer and a hosted request in the same Auto run.
                for candidate in self.select(context, role, query):
                    if candidate.local:
                        rule = self.policy.rule("ollama", candidate.name, role)
                        if rule.ollama_manifest_sha256 == candidate.revision:
                            return [
                                {
                                    "provider": "ollama",
                                    "model": candidate.name,
                                    "protocol": rule.protocol,
                                    "ollama_manifest_sha256": candidate.revision,
                                    "roles": [role],
                                }
                            ]
                    else:
                        for item in choices:
                            if (item["provider"], item["model"]) == (
                                candidate.provider,
                                candidate.name,
                            ):
                                return [
                                    {
                                        **item,
                                        "_benchmark_connection": candidate.revision,
                                    }
                                ]
                raise CompatibilityError(
                    f"No benchmark-qualified {role} model for this query. Choose an explicit permitted model or check automatic routing status.",
                    status=503,
                    code="model_unavailable",
                )
            if not choices:
                raise CompatibilityError(
                    "No configured reasoning model is available for potbot.",
                    status=503,
                    code="model_unavailable",
                )
            return choices[:8]
        for record in records:
            if f"{record['provider']}/{record['model']}" == model:
                return [record]
        raise CompatibilityError(
            "The requested model is unavailable or disallowed.",
            status=404,
            code="model_not_found",
        )

    def _specialist_routes(
        self,
        context: WorkspaceContext,
        role: str,
        query: str | None,
        records: list[dict[str, Any]] | None = None,
        *,
        local_only: bool | None = None,
        allow_empty: bool = False,
    ) -> list[dict[str, Any]]:
        """Fresh qualified, granted candidates; prefer local without hiding hosted options."""
        if self.select is None:
            raise CompatibilityError(
                "Specialist routing unavailable", status=503, code="model_unavailable"
            )
        records = self._eligible(context) if records is None else records
        routes: list[dict[str, Any]] = []
        from potbot.evaluation.routing_probes import difficulty

        level = difficulty(query) if query is not None else None
        managed_names: set[str] = set()

        def add_managed(spec: PlacementSpec) -> None:
            if (
                self.managed_participant is None
                or level is None
                or spec.role != role
                or spec.level != level
                or spec.model in managed_names
                or len(routes) >= 8
            ):
                return
            try:
                rule = self.policy.rule("ollama", spec.model, role)
            except ScopeDeniedError:
                return
            if (
                rule.ollama_manifest_sha256 != spec.manifest
                or rule.ollama_runner != spec.runner
                or rule.ollama_generation != spec.profile
                or rule.input_microunits_per_million
                or rule.output_microunits_per_million
                or self.managed_participant.coordinator.authority.permitted(spec) is not True
            ):
                return
            # Cold-qualified demand candidates are not placed or advertised as
            # live by discovery. The managed participant admits actual use.
            routes.append(
                {
                    "provider": "ollama",
                    "model": spec.model,
                    "protocol": rule.protocol,
                    "ollama_manifest_sha256": spec.manifest,
                    "roles": [role],
                    "_placement_requirement": {
                        "role": role,
                        "difficulty": level,
                        "identity": spec.identity,
                        "scope": spec.scope,
                    },
                }
            )
            managed_names.add(spec.model)

        if self.managed_candidates is not None and level is not None:
            for spec in self.managed_candidates(context, role, level)[:8]:
                add_managed(spec)
        for candidate in self.select(context, role, query):
            if len(routes) >= 8:
                break
            if not candidate.granted or role not in candidate.roles:
                continue
            if local_only is True and not candidate.local:
                continue
            try:
                rule = self.policy.rule(candidate.provider, candidate.name, role)
            except ScopeDeniedError:
                continue
            # Automatic fallback has no authority for surprise charges.
            if rule.input_microunits_per_million or rule.output_microunits_per_million:
                continue
            if candidate.local:
                if rule.ollama_manifest_sha256 != candidate.revision:
                    continue
                if self.managed_participant is not None:
                    if self.placement_spec_for is not None and level is not None:
                        spec = self.placement_spec_for(candidate.name, role, level)
                        if spec is not None:
                            add_managed(spec)
                    continue
                routes.append(
                    {
                        "provider": "ollama",
                        "model": candidate.name,
                        "protocol": rule.protocol,
                        "ollama_manifest_sha256": candidate.revision,
                        "roles": [role],
                    }
                )
            elif self.policy.allow_prompt_disclosure:
                record = next(
                    (
                        r
                        for r in records
                        if (r["provider"], r["model"]) == (candidate.provider, candidate.name)
                        and role in r.get("roles", [])
                    ),
                    None,
                )
                if record is not None:
                    routes.append(
                        {
                            **record,
                            "roles": [role],
                            "_benchmark_connection": candidate.revision,
                        }
                    )
            if len(routes) >= 8:
                break
        if not routes and not allow_empty:
            raise CompatibilityError(
                f"No qualified available {role} candidate for this workload.",
                status=503,
                code="model_unavailable",
            )
        return routes

    def _validated_candidates(
        self,
        routes: list[dict[str, Any]],
        system: str,
        prompt: str,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        operation_id: str,
        cancelled: Callable[[], bool] | None,
    ) -> tuple[str, dict[str, int], str, int, str]:
        """Buffer automatic answers and fall back only after a known terminal response."""
        total = _usage(None)
        for index, route in enumerate(routes[:8], 1):
            if cancelled is not None and cancelled():
                raise OperationCancelledError("Automatic inference cancelled")
            # Return codes from _invoke are known completions. Exceptions may
            # hide a sent invocation and must never cause a blind retry.
            try:
                text, usage, finish = self._invoke(
                    route,
                    system,
                    prompt,
                    options,
                    lambda _: None,
                    operation_id,
                    cancelled,
                )
            except ProviderAPIError as error:
                # Only the managed participant proves that no user bytes were
                # attempted. Never generalize this to legacy/hosted errors.
                if (
                    self.managed_participant is not None
                    and "_placement_requirement" in route
                    and error.dispatched is False
                    and error.provider_error_code
                    in {
                        "managed_local_generation_unconfirmed",
                        "managed_placement_not_qualified",
                        "managed_placement_requirement_missing",
                    }
                ):
                    self.log.emit(
                        "routing.placement_held",
                        run_id=operation_id,
                        model=route["model"],
                        provider=route["provider"],
                    )
                    continue
                raise
            for key in total:
                total[key] += usage[key]
            valid = finish == "stop" and bool(text.strip())
            if valid and options.get("response_format") == "json_object":
                try:
                    strict_object(text, maximum=32768)
                except InvalidInputError:
                    valid = False
            if valid:
                on_text(text)
                return text, total, finish, index, route["provider"]
            self.log.emit(
                "routing.answer_rejected",
                run_id=operation_id,
                model=route["model"],
                provider=route["provider"],
                reason="invalid_completed_output",
            )
        raise CompatibilityError(
            "All eligible candidates returned incomplete or invalid answers.",
            status=502,
            code="provider_error",
        )

    def _invoke(
        self,
        model: dict[str, Any],
        system: str,
        prompt: str,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        operation_id: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, dict[str, int], str]:
        provider = model["provider"]
        selection = ProviderSelection(provider, model["model"], model.get("protocol"))
        request = ProviderRequest(
            selection,
            prompt=prompt,
            system=system,
            max_output_tokens=options["max_output_tokens"],
            timeout_seconds=min(120, self.policy.max_timeout_seconds),
            temperature=options["temperature"],
            top_p=options["top_p"],
            response_format=options.get("response_format", "text"),
            ollama_manifest_sha256=model.get("ollama_manifest_sha256"),
        )
        self.policy.authorize(request)
        from potbot.tools.secrets import CaptureRedactor

        def resolve(reference: str) -> str:
            key = self.credentials.resolve(reference)
            connection = model.get("_benchmark_connection")
            if connection is not None:
                from potbot.evaluation.routing_discovery import connection_id

                if connection_id(provider, key) != connection:
                    raise CompatibilityError(
                        "Provider connection changed. Select again.",
                        status=503,
                        code="model_unavailable",
                    )
            return key

        protected = CaptureRedactor(())
        if provider != "ollama":
            key = resolve(request.selection.credential_ref)
            protected = CaptureRedactor((key,))
            prompt_bytes = (prompt + system).encode("utf-8")
            if any(pattern in prompt_bytes for pattern in protected.patterns):
                raise CompatibilityError(
                    "A service credential cannot appear in a model prompt.",
                    status=403,
                    code="invalid_request_error",
                )
        self.log.emit(
            "model.query",
            run_id=operation_id,
            provider=provider,
            model=model["model"],
            bytes=len(prompt.encode()),
            content=prompt,
        )
        rate = self.policy.rule(provider, model["model"])
        estimate_tokens = len((prompt + system).encode()) + request.max_output_tokens
        if (
            rate.charge(estimate_tokens, request.max_output_tokens)
            > self.policy.max_cost_microunits
        ):
            raise CompatibilityError(
                "Estimated inference cost exceeds operator policy.",
                status=403,
                code="budget_exceeded",
            )
        # Secrets stay in the resolver and the client; never appear in events.
        managed_options: dict[str, Any] = {}
        if provider == "ollama" and self.managed_participant is not None:
            requirement = model.get("_placement_requirement")
            if (
                self.placement_spec_for is None
                or not isinstance(requirement, dict)
                or set(requirement) != {"role", "difficulty", "identity", "scope"}
            ):
                raise CompatibilityError(
                    "Managed route lacks an exact node requirement.",
                    status=503,
                    code="model_unavailable",
                )
            spec = self.placement_spec_for(
                model["model"], requirement["role"], requirement["difficulty"]
            )
            if (
                spec is None
                or spec.identity != requirement["identity"]
                or spec.scope != requirement["scope"]
                or spec.role != requirement["role"]
                or spec.level != requirement["difficulty"]
            ):
                raise CompatibilityError(
                    "Managed placement requirement changed.",
                    status=503,
                    code="model_unavailable",
                )
            managed_options = {
                "managed_participant": self.managed_participant,
                "placement_spec_for": lambda _request: spec,
            }
        client = self.client_factory(
            resolve,
            authorize=self.policy.authorize,
            **self.policy.transport_options(),
            **managed_options,
        )
        output: list[str] = []
        usage: dict[str, int] = _usage(None)
        finish: str | None = None
        reported_usage: dict[str, Any] | None = None
        invocation_id = uuid4()
        try:
            for event in client.stream(request, invocation_id, cancelled=cancelled):
                if isinstance(event, ProviderTextDelta):
                    output.append(event.text)
                    on_text(event.text)
                elif isinstance(event, ProviderCompleted):
                    if event.usage is None and is_compatible_provider(provider):
                        raise CompatibilityError(
                            "The compatible service did not report token usage.",
                            status=502,
                            code="provider_error",
                        )
                    reported_usage = event.usage.to_dict() if event.usage else None
                    usage = _usage(reported_usage)
                    finish = event.finish_reason
        finally:
            client.close()
        if finish is None:
            raise CompatibilityError(
                "The model did not complete its response.",
                status=502,
                code="provider_error",
            )
        self.log.emit(
            "model.response",
            run_id=operation_id,
            provider=provider,
            model=model["model"],
            content="".join(output),
            bytes=sum(len(p.encode()) for p in output),
        )
        self.log.emit(
            "model.complete",
            run_id=operation_id,
            provider=provider,
            model=model["model"],
            usage=usage,
            finish_reason=finish,
        )
        result_text = "".join(output)
        # Potbot's reasoning route and explicitly reasoning-capable direct
        # routes are Pondles; a coding route is not a reasoning result.
        requested = options.get("model")
        if self.defer_interactive_publication:
            # Scoped research synthesis must validate citations before publishing.
            return result_text, usage, finish
        if finish != "stop":
            notify_event("inference.incomplete")
        elif requested == "potbot" or (
            requested != "potbot-coding" and "reasoning" in model.get("roles", ())
        ):
            publish_result(
                result_id=invocation_id,
                provider=provider,
                model=model["model"],
                role=options.get("_reasoning_role", "reasoning"),
                source="interactive",
                finish_reason=finish,
                text=result_text,
                usage=reported_usage,
                redactor=protected,
            )
        else:
            notify_event("inference.completed")
        return result_text, usage, finish

    def preflight(self, context: WorkspaceContext, options: dict[str, Any]) -> None:
        """Validate recognized bounded Home facts before streaming; no native call."""
        if options.get("potbot_public_test_grant") is not None:
            if self.public_home_dispatch is None:
                raise CompatibilityError(
                    "Scoped public hosted Home dispatch service is not installed.",
                    status=503,
                    code="model_unavailable",
                )
            self.public_home_dispatch.preflight(context, options)
            return
        if options["model"] == "potbot" and self.home_creator_route is not None:
            try:
                recognized = supplied_fact_from_home(context, options)
                if recognized is not None:
                    from potbot.controller.home_ordinary_answer import (
                        plan_supplied_fact,
                    )

                    plan_supplied_fact(context, recognized[1])
                    return
            except InvalidInputError as error:
                raise CompatibilityError("Invalid bounded supplied-fact request.") from error
        if options.get("potbot_supplied_fact") is not None:
            raise CompatibilityError(
                "Host supplied-fact route is unavailable.",
                status=503,
                code="model_unavailable",
            )
        self._route(context, options["model"])

    def stream(
        self,
        context: WorkspaceContext,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        operation_id: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> FinalAnswer:
        workflow = options["model"] == "potbot"
        if options.get("potbot_public_test_grant") is not None:
            if self.public_home_dispatch is None:
                raise CompatibilityError(
                    "Scoped public hosted Home dispatch service is not installed.",
                    status=503,
                    code="model_unavailable",
                )
            return self.public_home_dispatch(context, options, on_text, operation_id, cancelled)
        if workflow and self.home_creator_route is not None:
            try:
                recognized = supplied_fact_from_home(context, options)
            except InvalidInputError as error:
                raise CompatibilityError("Invalid bounded supplied-fact request.") from error
            if recognized is not None:
                t0 = time.monotonic()
                self.log.emit(
                    "api.query",
                    run_id=operation_id,
                    model=options["model"],
                    bytes=len(options["prompt"].encode()),
                    content=options["prompt"],
                )
                notify_event("reasoning.started")
                try:
                    fact = self.home_creator_route.run(context, options, operation_id, cancelled)
                    if fact is None or fact.answer.text is None:
                        raise StateMismatchError("Recognized supplied-fact route lost its result")
                    if cancelled and cancelled():
                        raise OperationCancelledError("Home request cancelled")
                    self.log.emit(
                        "reasoning.verified_fact.completed",
                        run_id=operation_id,
                        route_status=fact.route_status,
                        provider=fact.provider,
                        candidate_status=fact.answer.candidate_status,
                        answer_origin=fact.answer.answer_origin,
                        quality_eligible=fact.quality_eligible,
                        invocations=fact.invocations,
                    )
                    on_text(fact.answer.text)
                    self.log.emit(
                        "api.response",
                        run_id=operation_id,
                        model=options["model"],
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        bytes=len(fact.answer.text.encode()),
                        usage=fact.usage,
                        invocations=fact.invocations,
                        content=fact.answer.text,
                    )
                    notify_event("reasoning.completed", invocations=fact.invocations)
                    return FinalAnswer(
                        fact.answer.text,
                        fact.usage,
                        "stop",
                        fact.provider,
                        fact.invocations,
                    )
                except Exception as error:
                    notify_event(
                        "reasoning.interrupted"
                        if isinstance(error, OperationCancelledError)
                        else "reasoning.failed"
                    )
                    self.log.emit(
                        "api.failure",
                        run_id=operation_id,
                        model=options["model"],
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        failure_kind=type(error).__name__,
                    )
                    if isinstance(error, StateMismatchError):
                        raise CompatibilityError(
                            "Managed verified-fact synthesis did not produce a validated result.",
                            status=502,
                            code="provider_error",
                        ) from error
                    if isinstance(error, InvalidInputError):
                        raise CompatibilityError(
                            "Invalid bounded supplied-fact request."
                        ) from error
                    raise
        if options.get("potbot_supplied_fact") is not None:
            raise CompatibilityError(
                "Host supplied-fact route is unavailable.",
                status=503,
                code="model_unavailable",
            )
        select_forks = self.select_forks
        fork_enabled = bool(
            workflow
            and self.specialized_routing
            and self.reasoning_investigator is not None
            and self.select_forks is not None
            and self.managed_participant
            is None  # Atomic multi-lease fork admission is a separate requirement.
        )
        try:
            routes = self._route(
                context, options["model"], options["system"] + "\n" + options["prompt"]
            )
        except CompatibilityError as exc:
            if not fork_enabled or exc.code != "model_unavailable":
                raise
            # Seed only the investigator's graph metadata. The node selector
            # never invokes this unqualified record as an implicit fallback.
            routes = self._eligible(context) or [{"provider": "potbot", "model": "fork-only"}]

        self.log.emit(
            "api.query",
            run_id=operation_id,
            model=options["model"],
            bytes=len(options["prompt"].encode()),
            content=options["prompt"],
        )
        started = time.monotonic()
        total = _usage(None)
        outputs: list[str] = []
        final_text = ""
        finish = "stop"
        invocations = 0
        final_provider = routes[-1]["provider"]
        workflow = options["model"] == "potbot"
        if workflow:
            notify_event("reasoning.started")
        try:
            if (
                not workflow
                and self.specialized_routing
                and virtual_role(options["model"]) is not None
            ):
                final_text, total, finish, invocations, final_provider = self._validated_candidates(
                    routes,
                    options["system"],
                    options["prompt"],
                    options,
                    on_text,
                    operation_id,
                    cancelled,
                )
            elif not workflow:
                final_text, usage, finish = self._invoke(
                    routes[0],
                    options["system"],
                    options["prompt"],
                    options,
                    on_text,
                    operation_id,
                    cancelled,
                )
                invocations = 1
                total = usage
            elif self.reasoning_investigator is not None:
                from potbot.evaluation.routing_probes import difficulty

                def route_node(node_role: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
                    specialization = NODE_SPECIALIZATION[node_role]
                    query = (
                        options["prompt"]
                        + "\n"
                        + json.dumps(payload, ensure_ascii=False, sort_keys=True)
                    )
                    level = difficulty(query)
                    try:
                        candidates = self._specialist_routes(
                            context, specialization, query, allow_empty=fork_enabled
                        )
                    except CompatibilityError as error:
                        if error.code == "model_unavailable":
                            self.log.emit(
                                "reasoning.route.unavailable",
                                run_id=operation_id,
                                role=node_role,
                                specialization=specialization,
                                difficulty=level,
                            )
                        raise
                    self.log.emit(
                        "reasoning.route.evaluated",
                        run_id=operation_id,
                        role=node_role,
                        specialization=specialization,
                        difficulty=level,
                        candidates=len(candidates),
                    )
                    return candidates

                run = self.reasoning_investigator.run(
                    context=context,
                    run_id=operation_id,
                    task=options["prompt"],
                    system=options["system"],
                    models=routes,
                    options=options,
                    invoke=self._invoke,
                    on_text=on_text,
                    emit=self.log.emit,
                    cancelled=cancelled,
                    route_node=route_node if self.specialized_routing else None,
                    route_forks=(
                        lambda role, payload, bound: select_forks(
                            context,
                            role,
                            options["prompt"]
                            + "\n"
                            + json.dumps(payload, ensure_ascii=False, sort_keys=True),
                            options,
                            bound,
                        )
                    )
                    if fork_enabled and select_forks is not None
                    else None,
                )
                final_text, total, finish = run.text, run.usage, run.finish_reason
                final_provider = run.provider
                invocations = run.invocations
                self.log.emit(
                    "reasoning.tree.completed",
                    run_id=operation_id,
                    tree_path=str(run.tree_path),
                    evidence_status=run.evidence_status,
                )
            else:
                # Three bounded, auditable *outputs*: proposal, review, synthesis.
                # No hidden chain-of-thought is returned or recorded.
                count = self.max_potbot_calls
                for index in range(count):
                    provider = routes[index % len(routes)]
                    self.log.emit(
                        "reasoning.stage",
                        run_id=operation_id,
                        stage=("proposal", "critique", "synthesis")[index],
                        provider=provider["provider"],
                        model=provider["model"],
                    )
                    if index == 0:
                        system = (
                            options["system"]
                            + "\nProvide a concise draft answer with supporting evidence and uncertainties."
                        )
                        prompt = options["prompt"]
                    elif index == count - 1:
                        system = (
                            options["system"]
                            + "\nProduce the best final answer. Resolve weaknesses in the drafts. Do not reveal private intermediate deliberation."
                        )
                        prompt = options["prompt"] + "\n\nPrior draft(s):\n" + "\n\n".join(outputs)
                    else:
                        system = (
                            options["system"]
                            + "\nReview the draft for mistakes, missing evidence and alternatives. Return a concise review."
                        )
                        prompt = options["prompt"] + "\n\nDraft:\n" + outputs[-1]
                    # Constrain intermediate output, context and cumulative calls.
                    prompt = prompt[: min(self.policy.max_prompt_bytes // 2, 60000)]
                    system = system[:12000]
                    final = index == count - 1
                    emit = on_text if final else (lambda _delta: None)
                    role = (
                        "synthesizer" if final else ("critic" if index else "hypothesis_generator")
                    )
                    if self.specialized_routing:
                        stage_routes = self._specialist_routes(
                            context, NODE_SPECIALIZATION[role], prompt
                        )
                        result, usage, finish, attempts, final_provider = (
                            self._validated_candidates(
                                stage_routes,
                                system,
                                prompt,
                                {**options, "_reasoning_role": role},
                                emit,
                                operation_id,
                                cancelled,
                            )
                        )
                        invocations += attempts
                    else:
                        result, usage, finish = self._invoke(
                            provider,
                            system,
                            prompt,
                            {**options, "_reasoning_role": role},
                            emit,
                            operation_id,
                            cancelled,
                        )
                        invocations += 1
                    outputs.append(result[:18000])
                    final_text = result
                    for name in total:
                        total[name] += usage[name]
                    if finish != "stop":
                        break
                if finish != "stop":
                    raise CompatibilityError(
                        "The reasoning workflow did not complete.",
                        status=502,
                        code="provider_error",
                    )
            self.log.emit(
                "api.response",
                run_id=operation_id,
                model=options["model"],
                duration_ms=int((time.monotonic() - started) * 1000),
                bytes=len(final_text.encode()),
                usage=total,
                invocations=invocations,
                content=final_text,
            )
            answer = FinalAnswer(final_text, total, finish, final_provider, invocations)
            if workflow:
                notify_event(
                    "reasoning.completed" if finish == "stop" else "reasoning.interrupted",
                    invocations=invocations,
                )
            return answer
        except Exception as error:
            if isinstance(error, OperationCancelledError) or (
                isinstance(error, ProviderAPIError) and error.provider_error_code == "cancelled"
            ):
                notify_event("reasoning.interrupted" if workflow else "inference.cancelled")
            else:
                notify_event("reasoning.failed" if workflow else "inference.failed")
            self.log.emit(
                "api.failure",
                run_id=operation_id,
                model=options["model"],
                duration_ms=int((time.monotonic() - started) * 1000),
                failure_kind=type(error).__name__,
                **(
                    {"failure_code": "model_unavailable"}
                    if isinstance(error, CompatibilityError) and error.code == "model_unavailable"
                    else {}
                ),
                **(
                    {"provider_dispatched": error.dispatched}
                    if isinstance(error, ProviderAPIError)
                    else {}
                ),
            )
            raise


def chat_document(identifier: str, created: int, model: str, result: FinalAnswer) -> dict[str, Any]:
    return {
        "id": identifier,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": result.text},
                "logprobs": None,
                "finish_reason": result.finish_reason,
            }
        ],
        "usage": result.usage,
    }


def response_document(
    identifier: str, created: int, model: str, result: FinalAnswer
) -> dict[str, Any]:
    return {
        "id": identifier,
        "object": "response",
        "created_at": created,
        "model": model,
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": [
            {
                "id": "msg_" + uuid4().hex,
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": result.text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": result.usage["prompt_tokens"],
            "output_tokens": result.usage["completion_tokens"],
            "total_tokens": result.usage["total_tokens"],
        },
    }


def sse(event: dict[str, Any] | str, name: str | None = None) -> bytes:
    header = f"event: {name}\n" if name else ""
    data = (
        event
        if isinstance(event, str)
        else json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    )
    return (header + "data: " + data + "\n\n").encode("utf-8")
