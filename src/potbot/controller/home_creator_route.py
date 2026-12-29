"""Narrow real Home supplied-fact route with creator quality, not a general model.

A host-owned native manager may provide an observed exact profile, one
operation-bound admission, and a settled independently verified native receipt.
Until that manager is available, the bounded deterministic controller can answer
verified supplied facts; it never impersonates a model. No external provider,
tool, automatic runtime adoption, or generic fallback is authorized here.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from potbot.controller.home_ordinary_answer import (
    SOURCE,
    V5_MODEL_SCOPE,
    OrdinaryFactAnswer,
    SuppliedFactRequest,
    answer_supplied_fact,
    plan_supplied_fact,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, OperationCancelledError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.native_results import strict_object

_SHA = re.compile(r"[0-9a-f]{64}\Z")
_INTEGER = r"[+-]?[0-9]{1,10}"
# Exact full-message grammar, not fuzzy interpretation or eval().
_ARITHMETIC = re.compile(
    rf"(?:What is |Calculate )?({_INTEGER})\s*(plus|minus|times|multiplied by|divided by|[+*×÷/-])\s*({_INTEGER})"
    r"[?.]?(?: Give a one-sentence answer; use no tools or external services\.)?",
    re.IGNORECASE,
)
_TYPED_TASK = "State the requested supplied fact."
_LIMIT = 10**9


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise InvalidInputError(message)


def _native_require(ok: bool, message: str) -> None:
    if not ok:
        raise StateMismatchError(message)


def _request(actor: WorkspaceContext, source: dict[str, Any]) -> SuppliedFactRequest:
    return SuppliedFactRequest(actor, canonical_json(source), content_hash(source))


def supplied_fact_from_home(
    actor: WorkspaceContext, options: dict[str, Any]
) -> tuple[str, SuppliedFactRequest] | None:
    """Host parses literal operations, or a strictly explicit supplied-data request.

    A user's explicit facts are inputs to independent calculation and never
    external truth/authority. No conversational history, developer/system
    instruction, durable task or unsupported natural request is reinterpreted.
    """
    explicit = options.get("potbot_supplied_fact")
    if (
        options.get("model") != "potbot"
        or options.get("system")
        or options.get("potbot_task_id") is not None
    ):
        _require(explicit is None, "Typed supplied facts require an independent Home user turn")
        return None
    prompt = options.get("prompt")
    if explicit is not None:
        _require(
            prompt == "USER: " + _TYPED_TASK and type(explicit) is dict,
            "Explicit supplied facts require exactly the declared single-turn task",
        )
        _require(
            options.get("temperature") is None
            and options.get("top_p") is None
            and options.get("max_output_tokens", 0) >= 16,
            "Explicit supplied facts require a sufficient answer bound and no sampling overrides",
        )
        return _TYPED_TASK, _request(actor, explicit)
    if not isinstance(prompt, str) or not prompt.startswith("USER: "):
        return None
    # Never ignore sampling controls or request limits for an automatic shortcut.
    if (
        options.get("temperature") is not None
        or options.get("top_p") is not None
        or options.get("max_output_tokens", 0) < 16
    ):
        return None
    text = prompt[6:]
    m = _ARITHMETIC.fullmatch(text)
    if m is None:
        return None
    a, b = int(m[1]), int(m[3])
    if abs(a) > _LIMIT or abs(b) > _LIMIT:
        return None
    op = m[2].casefold()
    if op in ("plus", "+"):
        operation, operands = "multiply_add", [1, a, b]
    elif op in ("minus", "-"):
        operation, operands = "multiply_subtract", [1, a, b]
    elif op in ("times", "multiplied by", "*", "×"):
        operation, operands = "multiply_add", [a, b, 0]
    elif op in ("divided by", "/", "÷"):
        # Noninteger results are not within this automatic integer grammar.
        if b == 0 or a % b:
            return None
        operation, operands = "exact_divide", [a, b]
    else:
        return None
    source = {
        "schema": SOURCE,
        "operation": operation,
        "requested_field": "result",
        "kind": "integer",
        "data": {"operation": operation, "operands": operands},
    }
    return text, _request(actor, source)


@dataclass(frozen=True, slots=True)
class ObservedNativeOwner:
    """Trusted manager's independently observed live exact profile, not caller input."""

    owner_identity_sha256: str
    profile_json: str
    available: bool


@dataclass(frozen=True, slots=True)
class NativeFactLease:
    """Single operation managed-owner admission identity; not a role grant."""

    actor: WorkspaceContext
    operation_id: str
    owner_identity_sha256: str
    profile_sha256: str
    source_sha256: str
    wire_sha256: str
    scope: str
    difficulty: str
    admission_id: str


@dataclass(frozen=True, slots=True)
class SettledNativeFact:
    """Manager returns only a terminal receipt independently verified for this lease.

    Transport must bind actual owner + same socket, durable exactly-once intent,
    exact renderer/sampler/token/stop proof and terminal receipt; this contract
    does not construct those authorities or adopt unknown listening processes.
    """

    lease: NativeFactLease
    raw: str
    finish_reason: str
    input_tokens: int
    output_tokens: int
    receipt_sha256: str


class CreatorNativeRuntime(Protocol):
    def observe(self, actor: WorkspaceContext) -> ObservedNativeOwner | None: ...
    def admit(
        self,
        actor: WorkspaceContext,
        owner: ObservedNativeOwner,
        *,
        operation_id: str,
        profile_sha256: str,
        source_sha256: str,
        wire_sha256: str,
        scope: str,
        difficulty: str,
    ) -> NativeFactLease | None: ...
    def cancel_unstarted(self, lease: NativeFactLease) -> bool: ...
    def generate(
        self, lease: NativeFactLease, wire_json: str, *, cancelled: Callable[[], bool] | None
    ) -> SettledNativeFact: ...


@dataclass(frozen=True, slots=True)
class HomeFactResult:
    answer: OrdinaryFactAnswer
    usage: dict[str, int]
    provider: str
    invocations: int
    route_status: str
    quality_eligible: bool


class HomeCreatorRoute:
    """Actual Home boundary; host runtime injection is explicit and optional."""

    def __init__(self, runtime: CreatorNativeRuntime | None = None):
        self.runtime = runtime

    def run(
        self,
        actor: WorkspaceContext,
        options: dict[str, Any],
        operation_id: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> HomeFactResult | None:
        parsed = supplied_fact_from_home(actor, options)
        if parsed is None:
            return None
        if cancelled and cancelled():
            raise OperationCancelledError("Home request cancelled")
        task, request = parsed
        plan = plan_supplied_fact(actor, request)

        def controller(status: str, quality: bool = False) -> HomeFactResult:
            return HomeFactResult(
                plan.controller_answer,
                {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "potbot-controller",
                0,
                status,
                quality,
            )

        if not plan.model_candidate_allowed:
            return controller("controller_only_unknown")
        if plan.model_scope != V5_MODEL_SCOPE:
            return controller("controller_only_unqualified_scope")
        if self.runtime is None:
            return controller("native_manager_unavailable")
        # The actual qualified scope is standard only. Do not cold-load a
        # native owner for any unsupported difficulty.
        import json

        from potbot.evaluation.routing_probes import difficulty

        context = plan.model_context
        assert context is not None
        level = difficulty(task + json.dumps(context))
        if level != "standard":
            return controller("exact_creator_profile_not_qualified")
        owner = self.runtime.observe(actor)
        if owner is None:
            return controller("native_owner_unavailable")
        try:
            _native_require(
                type(owner) is ObservedNativeOwner
                and type(owner.available) is bool
                and _SHA.fullmatch(owner.owner_identity_sha256) is not None,
                "Native manager observation invalid",
            )
            if not owner.available:
                return controller("native_owner_unavailable")
            observed = strict_object(owner.profile_json, maximum=65536)
            _native_require(
                owner.profile_json == canonical_json(observed),
                "Native observed profile is not canonical",
            )
            from potbot.evaluation.home_ordinary_v5_formal import _request as native_wire
            from potbot.evaluation.publisher_release_catalogue import exact_profile_quality

            quality = exact_profile_quality(
                observed, model_scope=plan.model_scope, difficulty=level
            )
            if quality is None:
                return controller("exact_creator_profile_not_qualified")
            if (
                options.get("max_output_tokens", 0)
                < observed["base_native_profile"]["generation"]["max_output_tokens"]
            ):
                return controller("native_output_budget_unavailable", True)
            wire, packet = native_wire(observed, task, context)
            suffix = plan.model_system_suffix
            assert suffix is not None
            _native_require(
                wire["messages"][0]["content"] == packet.system + suffix,
                "Qualified compiler suffix changed",
            )
            wire_json = canonical_json(wire)
            wire_sha = hashlib.sha256(wire_json.encode("utf-8")).hexdigest()
            profile_sha = content_hash(observed)
            if cancelled and cancelled():
                raise OperationCancelledError("Home request cancelled")
            lease = self.runtime.admit(
                actor,
                owner,
                operation_id=operation_id,
                profile_sha256=profile_sha,
                source_sha256=request.source_sha256,
                wire_sha256=wire_sha,
                scope=V5_MODEL_SCOPE,
                difficulty=level,
            )
            if lease is None:
                return controller("native_admission_unavailable", True)
            _native_require(
                type(lease) is NativeFactLease
                and lease.actor == actor
                and lease.operation_id == operation_id
                and lease.owner_identity_sha256 == owner.owner_identity_sha256
                and lease.profile_sha256 == profile_sha
                and lease.source_sha256 == request.source_sha256
                and lease.wire_sha256 == wire_sha
                and lease.scope == V5_MODEL_SCOPE
                and lease.difficulty == "standard"
                and _SHA.fullmatch(lease.admission_id) is not None,
                "Managed native admission does not bind exact operation",
            )
            if cancelled and cancelled():
                _native_require(
                    self.runtime.cancel_unstarted(lease) is True,
                    "Managed native unstarted lease could not be safely cancelled",
                )
                raise OperationCancelledError("Home request cancelled")
            # No retry/fallback after generation starts or becomes uncertain.
            reply = self.runtime.generate(lease, wire_json, cancelled=cancelled)
            _native_require(
                type(reply) is SettledNativeFact
                and reply.lease == lease
                and _SHA.fullmatch(reply.receipt_sha256) is not None
                and reply.finish_reason == "stop"
                and type(reply.input_tokens) is int
                and 0
                < reply.input_tokens
                <= observed["base_native_profile"]["generation"]["context_tokens"]
                and type(reply.output_tokens) is int
                and 0
                < reply.output_tokens
                <= observed["base_native_profile"]["generation"]["max_output_tokens"],
                "Managed native completion is unverified, uncertain or outside budget",
            )
            result = answer_supplied_fact(
                actor, request, candidate_raw=reply.raw, finish_reason=reply.finish_reason
            )
            _native_require(
                result.text is not None and result.candidate_status == "matched",
                "Qualified native candidate failed independent central fact check",
            )
            result = replace(result, model_invocations=1, model_quality_verified=True)
            return HomeFactResult(
                result,
                {
                    "prompt_tokens": reply.input_tokens,
                    "completion_tokens": reply.output_tokens,
                    "total_tokens": reply.input_tokens + reply.output_tokens,
                },
                "potbot-native-creator-v5",
                1,
                "managed_native_verified_slot",
                True,
            )
        finally:
            release = getattr(self.runtime, "release_observation", None)
            if release is not None:
                release(actor, owner)
