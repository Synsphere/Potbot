"""Operator-only access to FlowProviders through Potbot's existing credential profile.

This command never runs as a task, grants agent access or edits routing policy.
Native requests and saved job handles come from bounded JSON on stdin.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from flowproviders import InferenceRequest, InferenceResult, InputFile, UniversalProviderClient
from flowproviders.universal_transport import provider_root

from potbot.domain.errors import DomainError, InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.provider_routes import ProviderRoutes
from potbot.service_credentials import ServiceCredentials

_MAX_DOCUMENT = 64 * 1024 * 1024
_MAX_RESPONSE = 16 * 1024 * 1024


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise InvalidInputError("Duplicate JSON key.")
    return values


def _document() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(_MAX_DOCUMENT + 1)
    if len(raw) > _MAX_DOCUMENT:
        raise InvalidInputError("Provider document too large.")
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise InvalidInputError("Expected a JSON object.")
    return value


def _request(provider: str, body: dict[str, Any]) -> InferenceRequest:
    allowed = {
        "operation",
        "model",
        "inputs",
        "parameters",
        "files",
        "timeout_seconds",
        "max_response_bytes",
    }
    files = body.get("files", {})
    if set(body) - allowed or not isinstance(files, dict):
        raise InvalidInputError("Invalid native request.")
    uploads = {}
    for name, part in files.items():
        if not isinstance(part, dict) or set(part) != {"filename", "mime_type", "base64"}:
            raise InvalidInputError("Files require a filename, MIME type and base64 payload.")
        uploads[name] = InputFile(
            part["filename"], base64.b64decode(part["base64"], validate=True), part["mime_type"]
        )
    request = InferenceRequest(
        provider, **{k: v for k, v in body.items() if k != "files"}, files=uploads
    )
    if request.max_response_bytes > _MAX_RESPONSE or request.timeout_seconds > 300:
        raise InvalidInputError("Request exceeds the operator limits.")
    return request


def _emit(value: object) -> None:
    print(json.dumps(value, allow_nan=False, ensure_ascii=True, separators=(",", ":")))


def _execute(args: argparse.Namespace, credentials: ServiceCredentials) -> int:
    routes = ProviderRoutes()
    action: str = args.action
    if action == "catalog":
        _emit(
            [
                routes.metadata(p)
                for p in routes.ids
                if args.operation is None or args.operation in routes.specs[p].operations
            ]
        )
        return 0

    provider = routes.provider(args.provider)
    spec = routes.specs[provider]
    options = routes.options(provider, credentials.store)
    if action == "plan":
        with UniversalProviderClient(options={provider: options}) as client:
            _emit(
                {
                    **client.access_plan(provider).to_dict(),
                    "routes": routes.offers[provider],
                    "requiredConfiguration": [
                        f.name for f in routes.fields(provider) if f.required
                    ],
                }
            )
        return 0

    if not routes.fields(provider):
        raise ScopeDeniedError("External access only.")
    routes.validated_options(provider, options)
    origin = provider_root(spec, options)
    binding = content_hash(
        {
            "provider": provider,
            "profile": credentials.store.profile,
            "origin": origin,
            "options": options,
        }
    )
    request = None
    job = None
    endpoint = None
    if action == "submit":
        body = _document()
        if "endpoint" in body:
            endpoint = body.pop("endpoint")
            if (
                provider not in {"firefly", "meshy", "recraft", "runway", "tripo"}
                or not isinstance(endpoint, str)
                or not endpoint.startswith("/")
                or len(endpoint) > 128
                or any(
                    part in {"", ".", ".."} or not part.replace("-", "").replace("_", "").isalnum()
                    for part in endpoint[1:].split("/")
                )
            ):
                raise InvalidInputError("Choose a documented media endpoint.")
            # The native codec checks its exact operation-specific allowlist
            # before credential resolution. Never accept an origin override.
            options = {**options, "endpoint": endpoint}
        request = _request(provider, body)
        if request.operation not in spec.operations:
            raise InvalidInputError("Unsupported operation.")
    elif action in {"poll", "wait", "cancel", "download"}:
        record = _document()
        if set(record) != {"binding", "result"} or record["binding"] != binding:
            raise ScopeDeniedError("Result belongs to a different provider configuration.")
        job = InferenceResult.from_dict(record["result"])
        if job.provider != provider or job.operation not in spec.operations:
            raise ScopeDeniedError("Result belongs to a different provider.")
        if action == "download":
            if not 0 <= args.index < len(job.artifacts):
                raise InvalidInputError("Unknown artifact.")
            artifact = job.artifacts[args.index]
            with UniversalProviderClient() as client:
                path = client.download(
                    artifact,
                    args.destination,
                    allowed_hosts=(args.allow_host,) if args.allow_host else (),
                    max_bytes=_MAX_DOCUMENT,
                )
            _emit({"saved": str(path), "bytes": path.stat().st_size})
            return 0
        if job.done or not job.job_id:
            raise InvalidInputError("A pending job is required.")

    if request or job:
        target = request or job
        assert target is not None
        digest = content_hash(
            {
                "action": action,
                "binding": binding,
                "endpoint": endpoint,
                "request": target.to_dict(),
            }
        )
        if args.approve_disclosure_and_cost is None:
            _emit(
                {
                    "dispatched": False,
                    "action": action,
                    "provider": provider,
                    "operation": target.operation,
                    "endpoint": endpoint,
                    "model": target.model,
                    "approval": digest,
                    "cost": "unknown",
                }
            )
            return 0
        if args.approve_disclosure_and_cost != digest:
            raise ScopeDeniedError("Approval does not match this request.")

    def authorize(candidate: InferenceRequest) -> bool:
        if request is not None:
            return candidate.fingerprint == request.fingerprint
        return bool(
            job
            and (candidate.provider, candidate.operation, candidate.model)
            == (job.provider, job.operation, job.model)
            and candidate.inputs.get("job_id") == job.job_id
            and candidate.inputs.get("job_action") == ("poll" if action == "wait" else action)
        )

    with UniversalProviderClient(
        credentials.resolve_route_secret, options={provider: options}, authorize=authorize
    ) as client:
        if action == "models":
            _emit([model.to_dict() for model in client.list_models(provider)])
            return 0
        if action == "tools":
            _emit(client.list_tools(provider))
            return 0
        if request is not None:
            result = client.submit(request)
        else:
            assert job is not None
            try:
                if action == "wait":
                    result = client.wait(job, timeout=300, max_polls=100)
                elif action == "poll":
                    result = client.poll(job)
                else:
                    result = client.cancel(job)
            except DomainError as error:
                saved = getattr(error, "result", None) or job
                _emit({"binding": binding, "result": saved.to_dict(include_data=True)})
                raise
        _emit({"binding": binding, "result": result.to_dict(include_data=True)})
        return 1 if result.status == "failed" else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot providers", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("catalog", help="offline catalogue of routes and offers").add_argument(
        "--operation"
    )
    for action in ("plan", "models", "tools", "submit", "poll", "wait", "cancel", "download"):
        command = commands.add_parser(action, allow_abbrev=False)
        command.add_argument("provider")
        if action in {"submit", "poll", "wait", "cancel"}:
            command.add_argument(
                "--approve-disclosure-and-cost",
                metavar="SHA256",
                help="approve the exact stdin request reviewed in a dry run",
            )
        elif action == "download":
            command.add_argument("index", type=int)
            command.add_argument("destination", type=Path)
            command.add_argument("--allow-host", help="exact CDN hostname for a remote artifact")
    args = parser.parse_args(argv)
    try:
        return _execute(args, ServiceCredentials())
    except DomainError as error:
        _emit_error(error.code.value)
    except (OSError, TypeError, ValueError, KeyError, RecursionError, OverflowError):
        _emit_error("invalid_document_or_io")
    return 2


def _emit_error(code: str) -> None:
    print(json.dumps({"error": code}), file=sys.stderr)
