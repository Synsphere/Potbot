"""Operation-bound direct native Home V5 transport, not a qualification issuer."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from potbot.controller.home_creator_route import NativeFactLease, SettledNativeFact
from potbot.domain.errors import OperationCancelledError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation import home_structured_observer_collect as collect
from potbot.evaluation.agentic_qualification_policy import require
from potbot.evaluation.home_direct_signing import _publish


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def settle_owned_completion(
    lease: NativeFactLease,
    wire: str,
    *,
    profile: dict[str, Any],
    descriptor: dict[str, Any],
    runtime_environment: dict[str, Any],
    binary: Path,
    log: Path,
    startup_trace: str,
    journal_directory: Path,
    guard: Callable[[], None],
    cancelled: Callable[[], bool] | None = None,
) -> SettledNativeFact:
    """One admitted completion, actual owner-bound auxiliary and socket proof.

    Only hashes of request/result, token ids, and measured native observations
    are persisted in the operation journal. The dedicated native trace stays
    private with the owner session. A durable intent without terminal is never
    converted to a successful receipt, retried, or adopted by a fresh manager.
    """
    require(
        lease.wire_sha256 == _sha(wire)
        and lease.profile_sha256 == content_hash(profile)
        and lease.owner_identity_sha256 == receipts.process_identity(profile, descriptor),
        "Native Home lease does not match observed runtime",
    )
    p = profile["base_native_profile"]
    req = native._strict_json(wire)
    started = datetime.now(UTC)
    seen: set[str] = set()
    holder: dict[str, Any] = {}
    http = collect.ObserverHTTP(
        profile,
        descriptor,
        binary,
        approved_completion_wire_hashes=frozenset({lease.wire_sha256}),
        runtime_environment=runtime_environment,
    )
    trace = collect.TraceWindow(log, runtime_environment["native_log_identity_sha256"])

    def check() -> None:
        if cancelled and cancelled():
            raise OperationCancelledError("Managed native Home operation cancelled")
        guard()

    def auxiliary(route: str, body: dict[str, Any]) -> dict[str, Any]:
        check()
        raw, witness = http.request(route, canonical_json(body), deadline_seconds=15)
        result = {
            "request_json": canonical_json(body),
            "raw_response_json": raw,
            "socket": witness,
        }
        receipts._auxiliary(
            result,
            profile,
            descriptor,
            lease.owner_identity_sha256,
            route,
            body,
            started,
            datetime.now(UTC),
            seen,
        )
        return result

    try:
        template = auxiliary(
            "/apply-template",
            {
                "messages": req["messages"],
                "chat_template_kwargs": req["chat_template_kwargs"],
            },
        )
        prompt = native._strict_json(template["raw_response_json"])["prompt"]
        require(
            type(prompt) is str
            and 0 < len(prompt.encode()) <= native.MAX_WIRE_BYTES
            and prompt.endswith(native.PURE_GENERATION_PROMPT)
            and all(prompt.count(m["content"]) == 1 for m in req["messages"]),
            "Native Home rendered prompt differs",
        )
        tokenized = auxiliary("/tokenize", {"content": prompt, "add_special": False})
        tokens = native._strict_json(tokenized["raw_response_json"])["tokens"]
        require(
            type(tokens) is list
            and 0 < len(tokens)
            and all(type(t) is int and 0 <= t < 2**31 for t in tokens)
            and len(tokens) + p["generation"]["max_output_tokens"] + 16
            <= p["generation"]["context_tokens"],
            "Native Home actual context budget failed",
        )
        check()

        def before(witness: dict[str, Any]) -> None:
            check()
            receipts._socket(
                witness,
                profile,
                descriptor,
                lease.owner_identity_sha256,
                "/v1/chat/completions",
                wire,
                started,
                datetime.now(UTC),
                seen,
            )
            statement = {
                "schema": "potbot.home-live-native-intent/1",
                "admission_id": lease.admission_id,
                "operation_sha256": _sha(lease.operation_id),
                "workspace_sha256": _sha(str(lease.actor.workspace_id)),
                "principal_sha256": _sha(str(lease.actor.principal_id)),
                "profile_sha256": lease.profile_sha256,
                "owner_identity_sha256": lease.owner_identity_sha256,
                "scope": lease.scope,
                "difficulty": lease.difficulty,
                "source_sha256": lease.source_sha256,
                "wire_sha256": lease.wire_sha256,
                "rendered_prompt_sha256": _sha(prompt),
                "token_ids_sha256": content_hash(tokens),
                "prompt_tokens": len(tokens),
                "template_sha256": content_hash(template),
                "tokenize_sha256": content_hash(tokenized),
                "socket_sha256": content_hash(witness),
                "timestamp": datetime.now(UTC).isoformat(),
            }
            _publish(journal_directory / "intent.json", statement)
            holder.update(witness=witness, statement=statement)
            trace.mark()

        raw, completion = http.request(
            "/v1/chat/completions",
            wire,
            before_send=before,
            final_guard=check,
            deadline_seconds=180,
        )
        require(bool(holder) and completion == holder["witness"], "Native Home intent lost")
        content, finish = native._response(raw, p, len(tokens))
        require(finish == "stop", "Native Home generation did not settle at stop")
        response = native._strict_json(raw)
        verbose = response["__verbose"]
        ids = verbose["tokens"]
        require(
            type(ids) is list
            and 2 <= len(ids) <= p["generation"]["max_output_tokens"]
            and all(type(v) is int and 0 <= v < 2**31 for v in ids)
            and ids[-1] == native.PURE_EOS_ID
            and all(v not in native.PURE_EOG for v in ids[:-1]),
            "Native Home output token boundary invalid",
        )
        sample = native._native_observation(
            p,
            req,
            {
                "schema": native.NATIVE_OBSERVATION_SCHEMA,
                "source": "independent_owner_bound_runtime",
                "sampler_chain": p["native_sampling"]["effective_chain"],
                "raw_settings_json": canonical_json(verbose["generation_settings"]),
                "native_trace": trace.sampling_trace(),
            },
        )
        require(verbose.get("content") == content, "Native Home raw content differs")
        full = auxiliary("/detokenize", {"tokens": ids})
        body = auxiliary("/detokenize", {"tokens": ids[:-1]})
        token_observation = {
            "schema": native.PURE_TOKEN_OBSERVATION,
            "source": "independent_owner_bound_runtime",
            "owner_identity_sha256": lease.owner_identity_sha256,
            "intent_id": lease.admission_id,
            "observed_gguf_sha256": p["model"]["gguf_sha256"],
            "observed_tokenizer_sha256": p["model"]["tokenizer_sha256"],
            "observed_runtime_sha256": content_hash(p["runtime"]),
            "observed_launch_descriptor": p["native_token_integrity"]["launch_descriptor"],
            "startup_tokenizer_trace": startup_trace,
            "full_decode": {
                "request_token_ids": ids,
                "raw_response_json": full["raw_response_json"],
            },
            "body_decode": {
                "request_token_ids": ids[:-1],
                "raw_response_json": body["raw_response_json"],
            },
        }
        generation = native._pure_token_observation(
            p,
            token_observation,
            response,
            prompt,
            content,
            lease.owner_identity_sha256,
            lease.admission_id,
        )
        check()
        terminal = {
            "schema": "potbot.home-live-native-terminal/1",
            "admission_id": lease.admission_id,
            "intent_sha256": content_hash(holder["statement"]),
            "owner_identity_sha256": lease.owner_identity_sha256,
            "raw_response_sha256": _sha(raw),
            "sampler_sha256": content_hash(sample),
            "generation_sha256": content_hash(generation),
            "full_decode_socket_sha256": content_hash(full["socket"]),
            "body_decode_socket_sha256": content_hash(body["socket"]),
            "completion_socket_sha256": content_hash(completion),
            "finish": finish,
            "input_tokens": len(tokens),
            "output_tokens": response["usage"]["completion_tokens"],
            "timestamp": datetime.now(UTC).isoformat(),
        }
        _publish(journal_directory / "terminal.json", terminal)
        return SettledNativeFact(
            lease,
            content,
            finish,
            len(tokens),
            terminal["output_tokens"],
            content_hash(terminal),
        )
    finally:
        trace.close()
