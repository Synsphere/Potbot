"""Inventory Potbot's CPU Ollama registry and connected provider catalogues.

Discovery never grants a role. The only work allowed without a deployment
grant is a fixed synthetic probe against a pinned, local, CPU-only model.
"""

from __future__ import annotations

import hmac
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.evaluation.fork_benchmark import SYSTEM
from potbot.evaluation.routing_evidence import Candidate, Evidence, Grade, Score
from potbot.evaluation.routing_probes import ROLES, probe
from potbot.evaluation.routing_resources import (
    Capacity,
    ProbeDeferred,
    RunnerObservation,
    spare_ram,
)
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.model_io_adapters import adapt_input, adapt_output, contract_from_shape
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.providers import (
    HostedProviderClient,
    ProviderCompleted,
    ProviderSelection,
    ProviderTextDelta,
)
from potbot.models.providers.contracts import is_known_non_text_model, model_name
from potbot.models.providers.ollama_cpu import _json
from potbot.models.providers.protocols import GeminiRepairRequest


def local_inventory(
    *, resident: bool = False, runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER
) -> list[dict[str, Any]]:
    import httpx

    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        rows = _json(
            client,
            "GET",
            "/api/ps" if resident else "/api/tags",
            time.monotonic() + 5,
            lambda: False,
            maximum=256 * 1024,
            dispatched=False,
            runner=runner,
        ).get("models")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise InvalidInputError("Invalid local inventory")
    return rows


def _resident(runner: LocalOllamaRunner) -> frozenset[tuple[str, str]]:
    rows = (
        local_inventory(resident=True)
        if runner == DEFAULT_OLLAMA_RUNNER
        else local_inventory(resident=True, runner=runner)
    )
    counts = Counter(row.get("name") for row in rows if isinstance(row.get("name"), str))
    return frozenset(
        (row["name"], row["digest"].removeprefix("sha256:"))
        for row in rows
        if isinstance(row.get("name"), str)
        and counts[row["name"]] == 1
        and isinstance(row.get("digest"), str)
        and type(row.get("size_vram")) is int
        and (row["size_vram"] == 0 if runner.device == "cpu" else row["size_vram"] > 0)
        and not row.get("remote_host")
        and not row.get("remote_model")
    )


def benchmark_capacity(reserve_mib: int, policy: HostedPolicy | None = None) -> Capacity | None:
    if not reserve_mib:
        return None
    assignments = (
        {
            r.model: (r.ollama_runner or DEFAULT_OLLAMA_RUNNER)
            for r in policy.rules
            if r.provider == "ollama"
        }
        if policy
        else {}
    )
    resident: set[tuple[str, str]] = set()
    for runner in policy.local_runners() if policy else (DEFAULT_OLLAMA_RUNNER,):
        try:
            resident.update(
                (tag, digest)
                for tag, digest in _resident(runner)
                if assignments.get(tag, DEFAULT_OLLAMA_RUNNER) == runner
            )
        except Exception:
            # A failed residency read gets no credit for weights in memory.
            pass
    return Capacity(spare_ram(reserve_mib), frozenset(resident))


def _parameters(row: dict[str, Any]) -> int | None:
    details = row.get("details")
    if isinstance(details, dict):
        match = re.fullmatch(
            r"(\d{1,6}(?:\.\d{1,4})?)\s*([KMBT])", str(details.get("parameter_size", "")).upper()
        )
        if match:
            return int(float(match[1]) * 1000 ** (" KMBT".index(match[2]))) or None
    return None


def _local_profile(runner: LocalOllamaRunner) -> str:
    return (
        ""
        if runner == DEFAULT_OLLAMA_RUNNER
        else content_hash(["ollama-loopback-v1", runner.to_dict()])
    )


def _candidate_profile(runner: LocalOllamaRunner, rule: RateRule | None, digest: str) -> str:
    profile = _local_profile(runner)
    if rule is not None and rule.local_variant is not None:
        profile = content_hash(
            ["ollama-variant-v1", profile, rule.local_variant.public_view(digest)]
        )
    if rule is not None and rule.ollama_generation is not None:
        profile = content_hash(["ollama-generation-v1", profile, rule.ollama_generation.to_dict()])
    return profile


def local_candidates(
    rows: list[dict[str, Any]],
    policy: HostedPolicy,
    *,
    runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER,
) -> list[Candidate]:
    counts = Counter(row.get("name") for row in rows if isinstance(row.get("name"), str))
    results = []
    for row in rows:
        try:
            name = model_name(row.get("name"))
        except InvalidInputError:
            continue
        digest = str(row.get("digest", "")).removeprefix("sha256:")
        size = row.get("size")
        if (
            counts[name] != 1
            or type(size) is not int
            or size <= 0
            or not re.fullmatch("[0-9a-f]{64}", digest)
            or row.get("remote_host")
            or row.get("remote_model")
            or re.search(r"[:/-]cloud(?:$|[-:])", name.lower())
            or is_known_non_text_model(name)
            or "embed" in name.lower()
        ):
            continue
        rule = next((r for r in policy.rules if r.provider == "ollama" and r.model == name), None)
        binding = rule.ollama_runner if rule else None
        if (binding or DEFAULT_OLLAMA_RUNNER) != runner:
            continue
        granted = rule is not None and rule.ollama_manifest_sha256 == digest
        if runner != DEFAULT_OLLAMA_RUNNER and not granted:
            continue
        if rule is not None and rule.local_variant is not None:
            if not granted:
                continue
            try:
                policy.verify_local_variant(name, digest)
            except StateMismatchError:
                continue
        roles = rule.roles if rule and granted else ROLES
        results.append(
            Candidate(
                "ollama",
                name,
                digest,
                roles,
                _parameters(row),
                size,
                granted,
                profile=_candidate_profile(runner, rule, digest),
            )
        )
    return results


def connection_id(provider: str, key: str) -> str:
    # Only a domain-separated opaque identity is retained in private state.
    return hmac.digest(
        key.encode(), b"potbot/automatic-routing/v1/" + provider.encode(), "sha256"
    ).hex()


class Discovery:
    def __init__(
        self, directory: HostedModelDirectory, context: WorkspaceContext, evidence: Evidence
    ):
        self.directory, self.context, self.evidence = directory, context, evidence
        self.policy = directory.policy
        self.connections: dict[str, str] = {}

    def _connection_id(self, provider: str) -> str:
        return connection_id(
            provider, self.directory.credentials.resolve("secret://providers/" + provider)
        )

    def scan(self) -> tuple[list[Candidate], dict[str, str]]:
        listing = self.directory.catalog(self.context)
        held: dict[str, str] = {}
        candidates = []
        for runner in self.policy.local_runners():
            key = "ollama" if runner == DEFAULT_OLLAMA_RUNNER else f"ollama:{runner.port}"
            try:
                rows = (
                    local_inventory()
                    if runner == DEFAULT_OLLAMA_RUNNER
                    else local_inventory(runner=runner)
                )
                local = local_candidates(rows, self.policy, runner=runner)
                if runner.device == "gpu":
                    resident = _resident(runner)
                    ready = [item for item in local if (item.name, item.revision) in resident]
                    if len(ready) != len(local):
                        held[key] = "gpu_model_not_preloaded"
                    local = ready
                candidates.extend(local)
            except Exception:
                held[key] = "inventory_unavailable"
        for item in listing["providers"]:
            provider = item["id"]
            if not item["configured"]:
                self.connections.pop(provider, None)
                continue
            if not item["generation_enabled"]:
                held[provider] = "policy_required"
                continue
            rules = [r for r in self.policy.rules if r.provider == provider]
            if not any(
                r.input_microunits_per_million == r.output_microunits_per_million == 0
                for r in rules
            ):
                held[provider] = "paid"
                continue
            try:
                connection = self._connection_id(provider)
                if not self.evidence.confirmed(provider, connection):
                    held[provider] = "free_project_confirmation_required"
                    continue
                if self.connections.get(provider) != connection or not item["catalog_cached"]:
                    records = self.directory.discover(self.context, provider)["models"]
                else:
                    records = [
                        m
                        for m in listing["models"]
                        if m["provider"] == provider and m["source"] == "provider_catalog"
                    ]
                if connection != self._connection_id(provider):
                    raise ScopeDeniedError("Connection changed during inventory")
                self.connections[provider] = connection
                before = len(candidates)
                for record in records:
                    if (
                        record["provider"] != provider
                        or not record["generation_enabled"]
                        or record.get("text_generation") is False
                        or is_known_non_text_model(record["model"])
                    ):
                        continue
                    rule = self.policy.rule(provider, record["model"])
                    if rule.input_microunits_per_million or rule.output_microunits_per_million:
                        continue
                    service = next(
                        (s.to_dict() for s in self.policy.compatible_services if s.id == provider),
                        None,
                    )
                    profile = content_hash([record["protocol"], service])
                    candidates.append(
                        Candidate(
                            provider, record["model"], connection, rule.roles, profile=profile
                        )
                    )
                if len(candidates) == before:
                    held[provider] = "no_eligible_text_models"
            except Exception:
                held[provider] = "catalog_unavailable"
        return candidates, held

    def current(self, m: Candidate, *, live: bool = False) -> bool:
        try:
            if m.local:
                if not m.granted:
                    return not m.profile
                rule = self.policy.rule(m.provider, m.name)
                self.policy.verify_local_variant(m.name, m.revision)
                if live:
                    runner = rule.ollama_runner or DEFAULT_OLLAMA_RUNNER
                    rows = local_inventory(runner=runner)
                    if not any(
                        item.name == m.name and item.revision == m.revision
                        for item in local_candidates(rows, self.policy, runner=runner)
                    ):
                        return False
                    if runner.device == "gpu" and (m.name, m.revision) not in _resident(runner):
                        return False
                    generation = rule.ollama_generation
                    if generation and generation.minimum_vram_fraction is not None:
                        resident = local_inventory(resident=True, runner=runner)
                        matching = [
                            row
                            for row in resident
                            if row.get("name") == m.name
                            and str(row.get("digest", "")).removeprefix("sha256:") == m.revision
                        ]
                        if (
                            len(matching) != 1
                            or type(matching[0].get("size")) is not int
                            or matching[0]["size"] <= 0
                            or type(matching[0].get("size_vram")) is not int
                            or not generation.minimum_vram_fraction * matching[0]["size"]
                            <= matching[0]["size_vram"]
                            <= matching[0]["size"]
                        ):
                            return False
                return (
                    rule.ollama_manifest_sha256 == m.revision
                    and _candidate_profile(
                        rule.ollama_runner or DEFAULT_OLLAMA_RUNNER, rule, m.revision
                    )
                    == m.profile
                )
            return (
                self.directory.credentials.configured(m.provider)
                and self._connection_id(m.provider) == m.revision
            )
        except Exception:
            return False

    def measure(
        self, score: Score, cancelled: Callable[[], bool], *, idle: Callable[[], bool]
    ) -> Grade:
        """Dispatch only the generated prompt, never its reference or prior answers."""
        m = score.model
        question = probe(score.role, score.level, score.total)
        policy = self.policy
        if not m.granted:
            if not m.local:
                raise ScopeDeniedError("Missing hosted grant")
            # The temporary policy never escapes this synthetic-only call.
            policy = replace(
                policy,
                allow_prompt_disclosure=False,
                rules=(
                    RateRule(
                        "ollama", m.name, 0, 0, (score.role,), ollama_manifest_sha256=m.revision
                    ),
                ),
            )
        rule = policy.rule(m.provider, m.name, score.role)
        if (
            rule.input_microunits_per_million
            or rule.output_microunits_per_million
            or (m.local and rule.ollama_manifest_sha256 != m.revision)
            or (not m.local and not self.evidence.confirmed(m.provider, m.revision))
        ):
            raise ScopeDeniedError("Benchmark authority changed")
        selection = ProviderSelection(m.provider, m.name, rule.protocol)
        runner = rule.ollama_runner or DEFAULT_OLLAMA_RUNNER
        generation = rule.ollama_generation
        adapter = generation.qualification_adapter if generation else None
        adapted = (
            adapt_input(
                adapter, m.name, SYSTEM, question.prompt, contract_from_shape(question.structured)
            )
            if adapter
            else None
        )
        request, _, _ = policy.request(
            {"provider": m.provider, "model": m.name, "role": score.role},
            {
                "prompt": adapted.user if adapted else question.prompt,
                **({"system": adapted.system} if adapted else {}),
                "temperature": 0,
                "max_output_tokens": min(
                    generation.qualification_output_tokens if generation else 48,
                    policy.max_output_tokens,
                ),
                "timeout_seconds": min(
                    generation.qualification_timeout_seconds if generation else 60,
                    policy.max_timeout_seconds,
                ),
                "seed": generation.seed
                if generation
                else (42 if selection.protocol not in ("messages", "responses") else None),
            },
        )
        if (
            adapted is None
            and question.structured is not None
            and selection.protocol
            in {
                "responses",
                "gemini",
                "chat_completions",
                "ollama_chat",
            }
        ):
            request = replace(request, response_format="json_object")
            policy.authorize(request)
        elif m.provider == "gemini" and m.name == "gemini-3.1-flash-lite":
            request = GeminiRepairRequest(
                selection,
                prompt=question.prompt,
                integer=True,
                temperature=0,
                seed=42,
                max_output_tokens=request.max_output_tokens,
                timeout_seconds=request.timeout_seconds,
            )
            policy.authorize(request)

        def resolve(ref: str) -> str:
            if m.local or ref != selection.credential_ref:
                raise ScopeDeniedError("Unexpected credential")
            value = self.directory.credentials.resolve(ref)
            if connection_id(m.provider, value) != m.revision:
                raise ScopeDeniedError("Benchmark connection changed")
            return value

        def guard() -> None:
            if cancelled() or not self.current(m):
                raise ScopeDeniedError("Benchmark stopped")

        def before_dispatch(*, cold: bool = False) -> None:
            guard()
            if not idle():
                raise ProbeDeferred("busy")
            if m.local and settings.minimum_available_ram_mib:
                spare = spare_ram(settings.minimum_available_ram_mib)
                # Residency can change between reservation and the provider's
                # own identity check. Recompute the full cold-load requirement.
                required = score.cold_bytes if cold else 0
                if spare is None or required is None or spare < required:
                    raise ProbeDeferred("ram_unknown" if spare is None else "ram_reserve")

        settings = self.evidence.settings
        guard()
        if m.local and runner.device == "gpu" and not self.current(m, live=True):
            raise ProbeDeferred("gpu_model_not_preloaded")
        observation = (
            RunnerObservation(m.revision, settings.measure_runner_memory, runner)
            if m.local
            else None
        )
        if observation and settings.maximum_runner_mib is not None and observation.before is None:
            raise ProbeDeferred("runner_unverified")
        client = HostedProviderClient(
            resolve, authorize=policy.authorize, **policy.transport_options()
        )
        text = []
        done = None
        started = time.monotonic()
        try:
            for event in client.stream(
                request,
                uuid4(),
                cancelled=cancelled,
                before_dispatch=before_dispatch,
                before_load=lambda: before_dispatch(cold=True),
                on_deployment=observation.observe if observation else None,
            ):
                if done is not None:
                    raise InvalidInputError("Unexpected event after completion")
                if isinstance(event, ProviderTextDelta):
                    text.append(event.text)
                elif isinstance(event, ProviderCompleted):
                    done = event
        finally:
            client.close()
        guard()
        if (
            not done
            or done.model != m.name
            or not done.usage
            or done.usage.input_tokens <= 0
            or done.usage.output_tokens <= 0
            or done.usage.output_tokens > request.max_output_tokens
            or done.finish_reason not in ("stop", "length")
        ):
            raise InvalidInputError("Unverified benchmark completion")
        elapsed = round((time.monotonic() - started) * 1000)
        loaded, peak = observation.readings() if observation else (None, None)
        raw = "".join(text)
        normalized = (
            adapt_output(
                adapter,
                raw,
                contract_from_shape(question.structured),
                finish_reason=done.finish_reason,
            )
            if adapter
            else raw
        )
        return Grade(
            done.finish_reason == "stop"
            and normalized is not None
            and question.accepts(normalized),
            done.usage.total_tokens,
            elapsed,
            loaded,
            peak,
        )
