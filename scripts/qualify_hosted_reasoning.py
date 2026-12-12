#!/usr/bin/env python3
"""Opt-in paid OpenAI/Gemini text reasoning smoke qualification.

Never automatically invoked by CI. Explicitly requires paid-call and disclosure
approval; never logs credentials or returned answer text. Tests a real provider
response, not the existence of a model name in a catalogue.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, ScopeDeniedError
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers import (
    HostedProviderClient,
    ProviderAPIError,
    ProviderCompleted,
    ProviderRequest,
    ProviderSelection,
    ProviderTextDelta,
)
from potbot.service_credentials import ServiceCredentials

_PROMPT = 'Reply with exactly this JSON object: {"qualification":"ok"}'
_SYSTEM = "Return a valid JSON object and do not use a tool or reveal private deliberation."


def _estimated_ceiling(request: ProviderRequest, policy: HostedPolicy) -> int:
    rule = policy.rule(request.selection.provider, request.selection.model, "reasoning")
    return rule.charge(len(request.disclosure_bytes), request.max_output_tokens)


def qualification_request(provider: str, model: str, policy: HostedPolicy) -> ProviderRequest:
    if provider not in {"openai", "gemini"}:
        raise InvalidInputError("Smoke qualification supports only native OpenAI and Gemini")
    rule = policy.rule(provider, model, "reasoning")
    if rule.model != model:
        raise ScopeDeniedError("Smoke qualification requires an exact provider model rule")
    request = ProviderRequest(
        ProviderSelection(provider, model, rule.protocol),
        prompt=_PROMPT,
        system=_SYSTEM,
        max_output_tokens=128,
        timeout_seconds=min(90, policy.max_timeout_seconds),
        response_format="json_object",
    )
    policy.authorize(request)
    if _estimated_ceiling(request, policy) > policy.max_cost_microunits:
        raise InvalidInputError("Qualification exceeds operator cost ceiling")
    return request


def qualify(
    request: ProviderRequest,
    policy: HostedPolicy,
    credentials: Any,
    *,
    client_factory: Any = HostedProviderClient,
) -> dict[str, Any]:
    """Exactly one provider call; no retries and no credential/answer logging."""
    client = client_factory(credentials.resolve, authorize=policy.authorize)
    pieces: list[str] = []
    completed: ProviderCompleted | None = None
    started = time.monotonic()
    try:
        for event in client.stream(request, uuid4()):
            if isinstance(event, ProviderTextDelta):
                pieces.append(event.text)
            elif isinstance(event, ProviderCompleted):
                completed = event
    finally:
        client.close()
    content = "".join(pieces)

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    try:
        record = json.loads(content, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        record = None
    usage = completed.usage if completed is not None else None
    if completed is None or completed.finish_reason != "stop" or usage is None:
        verdict = "completion_unverified"
    elif completed.model != request.selection.model:
        verdict = "model_identity_unverified"
    elif record != {"qualification": "ok"}:
        verdict = "content_mismatch"
    else:
        verdict = "pass"
    return {
        "schema_version": 1,
        "provider": request.selection.provider,
        "model": request.selection.model,
        "protocol": request.selection.protocol,
        "result": verdict,
        "finish_reason": completed.finish_reason if completed is not None else None,
        "usage": usage.to_dict() if usage is not None else None,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "prompt_sha256": hashlib.sha256((_SYSTEM + "\n" + _PROMPT).encode()).hexdigest(),
        "response_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "returned_model": completed.model if completed is not None else None,
        "qualified_for_production": False,
    }


def _live_report(
    request: ProviderRequest, policy: HostedPolicy, credentials: ServiceCredentials
) -> dict[str, Any]:
    try:
        return qualify(request, policy, credentials)
    except ProviderAPIError as error:
        return {
            "result": "provider_error",
            "failure_code": error.provider_error_code,
            "http_status": error.status_code,
            "dispatch_may_have_occurred": error.dispatched,
        }
    except Exception:
        # Unexpected failures must not expose raw response headers or imply that
        # no request was sent; resolving that uncertainty is an operator task.
        return {"result": "unconfirmed", "dispatch_may_have_occurred": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, choices=("openai", "gemini"))
    parser.add_argument("--model", required=True)
    parser.add_argument("--provider-policy", required=True, type=Path)
    parser.add_argument(
        "--allow-paid", action="store_true", help="explicitly authorize one provider request"
    )
    parser.add_argument(
        "--confirm-prompt-disclosure",
        action="store_true",
        help="allow the fixed synthetic test prompt to leave the host",
    )
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    blockers: list[str] = []
    credentials: ServiceCredentials | None = None
    policy: HostedPolicy | None = None
    request: ProviderRequest | None = None
    try:
        credentials = ServiceCredentials()
        if not credentials.configured(args.provider):
            blockers.append("credential_unavailable")
    except (CapabilityUnavailableError, InvalidInputError):
        blockers.append("credential_unavailable")
    try:
        policy = HostedPolicy.read(args.provider_policy)
    except InvalidInputError:
        blockers.append("policy_unavailable")
    else:
        if not policy.allow_prompt_disclosure:
            blockers.append("disclosure_disabled")
        if not any(
            rule.provider == args.provider
            and rule.model == args.model
            and "reasoning" in rule.roles
            for rule in policy.rules
        ):
            blockers.append("exact_model_not_enabled")
        if not {"disclosure_disabled", "exact_model_not_enabled"}.intersection(blockers):
            try:
                request = qualification_request(args.provider, args.model, policy)
            except (InvalidInputError, ScopeDeniedError):
                blockers.append("request_outside_policy")

    summary = {"provider": args.provider, "model": args.model}
    live = args.allow_paid and args.confirm_prompt_disclosure
    if not live or request is None or credentials is None or policy is None or blockers:
        print(
            json.dumps(
                {
                    **summary,
                    "status": "blocked" if blockers else "preflight_only",
                    "blockers": blockers,
                    "paid_request_sent": False,
                    "protocol": request.selection.protocol if request is not None else None,
                    "estimated_max_microunits": _estimated_ceiling(request, policy)
                    if request is not None and policy is not None
                    else None,
                },
                sort_keys=True,
            )
        )
        return 1 if blockers else 0

    report_file = None
    dispatch_may_have_occurred = False
    try:
        if args.report is not None:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            # Reserve the receipt before any paid call, including when the
            # destination is a dangling symlink or another run's receipt.
            report_file = args.report.open("x", encoding="utf-8", newline="\n")
            report_file.write(
                json.dumps({**summary, "status": "reserved", "do_not_replay": True}) + "\n"
            )
            report_file.flush()
            os.fsync(report_file.fileno())
        dispatch_may_have_occurred = True
        report = {
            **summary,
            "schema_version": 1,
            "protocol": request.selection.protocol,
            "request_sha256": request.fingerprint,
            "policy_sha256": policy.fingerprint,
            "estimated_max_microunits": _estimated_ceiling(request, policy),
            "qualified_for_production": False,
            **_live_report(request, policy, credentials),
        }
        serialized = json.dumps(report, indent=2, sort_keys=True)
        if report_file is not None:
            report_file.seek(0)
            report_file.write(serialized + "\n")
            report_file.truncate()
            report_file.flush()
            os.fsync(report_file.fileno())
        print(serialized)
        return 0 if report["result"] == "pass" else 1
    except OSError:
        print(
            json.dumps(
                {
                    **summary,
                    "status": "report_unavailable",
                    "dispatch_may_have_occurred": dispatch_may_have_occurred,
                },
                sort_keys=True,
            )
        )
        return 1
    finally:
        if report_file is not None:
            report_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
