"""Operator-owned disclosure and rate ceilings for paid hosted inference.

This policy contains no credentials. Provider endpoints come from the adapter or policy;
job payloads cannot supply an endpoint, credential reference or pricing rule.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import content_hash
from potbot.models.compatible_services import (
    MAX_COMPATIBLE_SERVICES,
    CompatibleService,
    is_compatible_provider,
)
from potbot.models.local_variants import LocalVariant, explicit_native_tag
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.providers import ProviderRequest, ProviderSelection, ProviderUsage
from potbot.models.providers.contracts import (
    OLLAMA_CPU_PROVIDER,
    allowed_protocols,
    model_name,
    provider_name,
)
from potbot.models.qwen_workflow import compact_qwen_packet

if TYPE_CHECKING:
    from potbot.models.reasoning_schema import ReasoningOutputSpec


def _integer(value: object, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise InvalidInputError(f"{name} is outside its supported bound.")
    return value


@dataclass(frozen=True, slots=True)
class RateRule:
    provider: str
    model: str
    input_microunits_per_million: int
    output_microunits_per_million: int
    roles: tuple[str, ...] = ("reasoning", "coding")
    protocol: str | None = None
    ollama_manifest_sha256: str | None = None
    ollama_runner: LocalOllamaRunner | None = None
    local_variant: LocalVariant | None = None
    ollama_generation: LocalGenerationProfile | None = None

    def __post_init__(self) -> None:
        if self.provider == OLLAMA_CPU_PROVIDER:
            if (
                self.model == "*"
                or not isinstance(self.ollama_manifest_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.ollama_manifest_sha256)
                or self.input_microunits_per_million != 0
                or self.output_microunits_per_million != 0
                or not self.roles
                or any(role not in MODEL_ROLES for role in self.roles)
                or len(set(self.roles)) != len(self.roles)
            ):
                raise InvalidInputError(
                    "An Ollama rule requires an exact model manifest, explicit roles and zero fees."
                )
            if self.ollama_runner is not None and not isinstance(
                self.ollama_runner, LocalOllamaRunner
            ):
                raise InvalidInputError("Invalid local Ollama runner.")
        elif self.ollama_manifest_sha256 is not None or self.ollama_runner is not None:
            raise InvalidInputError("Ollama runner and manifest pins require an Ollama rule.")
        if self.ollama_generation is not None and (
            self.provider != OLLAMA_CPU_PROVIDER
            or not isinstance(self.ollama_generation, LocalGenerationProfile)
            or (
                isinstance(self.ollama_generation.think, str)
                and "gpt-oss" not in self.model.casefold()
            )
            or (
                (self.ollama_runner or DEFAULT_OLLAMA_RUNNER).device == "cpu"
                and (
                    self.ollama_generation.gpu_layers is not None
                    or self.ollama_generation.minimum_vram_fraction is not None
                )
            )
        ):
            raise InvalidInputError(
                "Native generation profile requires a compatible Ollama runner."
            )
        if self.local_variant is not None and (
            self.provider != OLLAMA_CPU_PROVIDER
            or not isinstance(self.local_variant, LocalVariant)
            or not explicit_native_tag(self.model)
            or self.model.casefold() == self.local_variant.base_model.casefold()
            or self.ollama_manifest_sha256 == self.local_variant.base_manifest_sha256
        ):
            raise InvalidInputError("A local variant needs a distinct pinned Ollama deployment tag")
        if is_compatible_provider(self.provider) and self.model == "*":
            raise InvalidInputError("Compatible service generation requires an exact model rule.")

    @classmethod
    def from_dict(cls, value: object) -> RateRule:
        required = {
            "provider",
            "model",
            "input_microunits_per_million",
            "output_microunits_per_million",
        }
        if (
            not isinstance(value, dict)
            or not required <= value.keys()
            or set(value)
            - required
            - {
                "roles",
                "protocol",
                "ollama_manifest_sha256",
                "ollama_runner",
                "local_variant",
                "ollama_generation",
            }
        ):
            raise InvalidInputError("Provider rate rule has unsupported fields.")
        provider = provider_name(value["provider"])
        model = value["model"]
        if model != "*":
            model = model_name(model)
        if provider == OLLAMA_CPU_PROVIDER and "roles" not in value:
            raise InvalidInputError("Local CPU roles must be explicitly qualified")
        roles = value.get("roles", ["reasoning", "coding"])
        if (
            not isinstance(roles, list)
            or not roles
            or any(not isinstance(role, str) or role not in MODEL_ROLES for role in roles)
            or len(set(roles)) != len(roles)
        ):
            raise InvalidInputError(
                "Provider roles must be distinct supported workload identities."
            )
        protocol = value.get("protocol")
        if protocol is not None and (
            not isinstance(protocol, str) or protocol not in allowed_protocols(provider)
        ):
            raise InvalidInputError("The provider rate rule selects an unsupported protocol.")
        return cls(
            provider,
            model,
            _integer(value["input_microunits_per_million"], "Input rate", 0, 10**12),
            _integer(value["output_microunits_per_million"], "Output rate", 0, 10**12),
            tuple(roles),
            protocol,
            value.get("ollama_manifest_sha256"),
            LocalOllamaRunner.from_dict(value["ollama_runner"])
            if "ollama_runner" in value
            else None,
            LocalVariant.from_dict(value["local_variant"]) if "local_variant" in value else None,
            LocalGenerationProfile.from_dict(value["ollama_generation"])
            if "ollama_generation" in value
            else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "input_microunits_per_million": self.input_microunits_per_million,
            "output_microunits_per_million": self.output_microunits_per_million,
            "roles": list(self.roles),
            "protocol": self.protocol,
            **({"local_variant": self.local_variant.to_dict()} if self.local_variant else {}),
            **(
                {"ollama_generation": self.ollama_generation.to_dict()}
                if self.ollama_generation
                else {}
            ),
            **(
                {"ollama_manifest_sha256": self.ollama_manifest_sha256}
                if self.ollama_manifest_sha256 is not None
                else {}
            ),
            **(
                {"ollama_runner": self.ollama_runner.to_dict()}
                if self.ollama_runner is not None
                else {}
            ),
        }

    def charge(
        self, input_tokens: int, output_tokens: int, *, total_tokens: int | None = None
    ) -> int:
        # Unclassified provider-reported tokens use the more expensive ceiling.
        # Cache discounts are deliberately not assumed; operators must configure
        # rates covering any cache-write premiums and other per-token charges.
        extra = max(0, (total_tokens or 0) - input_tokens - output_tokens)
        numerator = (
            input_tokens * self.input_microunits_per_million
            + output_tokens * self.output_microunits_per_million
            + extra * max(self.input_microunits_per_million, self.output_microunits_per_million)
        )
        return _integer((numerator + 999999) // 1000000, "Calculated cost", 0, 2**53 - 1)


class _TransportOptions(TypedDict, total=False):
    compatible_service: Callable[[str], CompatibleService]
    local_runner: Callable[[str], LocalOllamaRunner]
    local_generation: Callable[[str], LocalGenerationProfile | None]
    verify_local_variant: Callable[[str, str | None], None]


@dataclass(frozen=True, slots=True)
class HostedPolicy:
    allow_prompt_disclosure: bool = False
    rules: tuple[RateRule, ...] = ()
    max_prompt_bytes: int = 262144
    max_output_tokens: int = 8192
    max_timeout_seconds: int = 300
    max_cost_microunits: int = 1000000
    compatible_services: tuple[CompatibleService, ...] = ()

    def __post_init__(self) -> None:
        runners = {rule.ollama_runner for rule in self.rules if rule.ollama_runner is not None}
        if len(runners) > 8 or len({runner.port for runner in runners}) != len(runners):
            raise InvalidInputError(
                "Use at most eight consistent loopback Ollama runner declarations."
            )
        if any(
            rule.ollama_generation is not None
            and (
                rule.ollama_generation.qualification_output_tokens > self.max_output_tokens
                or rule.ollama_generation.qualification_timeout_seconds > self.max_timeout_seconds
            )
            for rule in self.rules
        ):
            raise InvalidInputError("Native qualification profile exceeds provider policy limits.")
        ids = {service.id for service in self.compatible_services}
        if (
            len(ids) != len(self.compatible_services)
            or len(ids) > MAX_COMPATIBLE_SERVICES
            or any(
                is_compatible_provider(rule.provider) and rule.provider not in ids
                for rule in self.rules
            )
        ):
            raise InvalidInputError(
                "Compatible service identities must be distinct and registered in policy."
            )

    def compatible_service(self, provider: str) -> CompatibleService:
        for service in self.compatible_services:
            if service.id == provider:
                return service
        raise ScopeDeniedError(
            "This OpenAI-compatible service is not registered in operator policy."
        )

    def local_runners(self) -> tuple[LocalOllamaRunner, ...]:
        return (
            DEFAULT_OLLAMA_RUNNER,
            *sorted(
                {
                    rule.ollama_runner
                    for rule in self.rules
                    if rule.ollama_runner and rule.ollama_runner != DEFAULT_OLLAMA_RUNNER
                },
                key=lambda runner: runner.port,
            ),
        )

    def local_runner(self, model: str) -> LocalOllamaRunner:
        return self.rule(OLLAMA_CPU_PROVIDER, model).ollama_runner or DEFAULT_OLLAMA_RUNNER

    def local_generation(self, model: str) -> LocalGenerationProfile | None:
        return self.rule(OLLAMA_CPU_PROVIDER, model).ollama_generation

    def verify_local_variant(self, model: str, manifest: str | None) -> None:
        rule = self.rule(OLLAMA_CPU_PROVIDER, model)
        if rule.local_variant is not None:
            if manifest is None or manifest != rule.ollama_manifest_sha256:
                raise ScopeDeniedError("Local specialist deployment pin differs from policy")
            rule.local_variant.verify(manifest)

    def transport_options(self) -> _TransportOptions:
        options: _TransportOptions = {}
        if self.compatible_services:
            options["compatible_service"] = self.compatible_service
        if any(rule.ollama_runner is not None for rule in self.rules):
            options["local_runner"] = self.local_runner
        if any(rule.ollama_generation is not None for rule in self.rules):
            options["local_generation"] = self.local_generation
        if any(rule.local_variant is not None for rule in self.rules):
            options["verify_local_variant"] = self.verify_local_variant
        return options

    @classmethod
    def from_dict(cls, value: object) -> HostedPolicy:
        allowed = {
            "schema_version",
            "allow_prompt_disclosure",
            "rules",
            "max_prompt_bytes",
            "max_output_tokens",
            "max_timeout_seconds",
            "max_cost_microunits",
        }
        if (
            not isinstance(value, dict)
            or not allowed <= value.keys()
            or set(value) - allowed - {"compatible_services"}
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
        ):
            raise InvalidInputError("Hosted policy fields do not match schema version 1.")
        if type(value["allow_prompt_disclosure"]) is not bool:
            raise InvalidInputError("Disclosure permission must be explicit.")
        raw_rules = value["rules"]
        if not isinstance(raw_rules, list) or len(raw_rules) > 10000:
            raise InvalidInputError("Hosted policy requires a bounded rule list.")
        rules = tuple(RateRule.from_dict(rule) for rule in raw_rules)
        if len({(r.provider, r.model) for r in rules}) != len(rules):
            raise InvalidInputError("Provider/model rules must be distinct.")
        services = value.get("compatible_services", [])
        if not isinstance(services, list) or len(services) > MAX_COMPATIBLE_SERVICES:
            raise InvalidInputError("Hosted policy requires a bounded compatible service list.")
        return cls(
            value["allow_prompt_disclosure"],
            rules,
            _integer(value["max_prompt_bytes"], "Prompt bytes", 1, 1048576),
            _integer(value["max_output_tokens"], "Output tokens", 1, 1048576),
            _integer(value["max_timeout_seconds"], "Timeout", 1, 3600),
            _integer(value["max_cost_microunits"], "Cost allowance", 0, 2**53 - 1),
            tuple(CompatibleService.from_dict(service) for service in services),
        )

    @classmethod
    def read(cls, path: Path) -> HostedPolicy:
        try:
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError
            return cls.from_dict(json.loads(raw))
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            raise InvalidInputError(
                "The hosted provider policy is unreadable or invalid."
            ) from None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "schema_version": 1,
            "allow_prompt_disclosure": self.allow_prompt_disclosure,
            "rules": [rule.to_dict() for rule in self.rules],
            "max_prompt_bytes": self.max_prompt_bytes,
            "max_output_tokens": self.max_output_tokens,
            "max_timeout_seconds": self.max_timeout_seconds,
            "max_cost_microunits": self.max_cost_microunits,
        }
        if self.compatible_services:
            result["compatible_services"] = [
                service.to_dict() for service in self.compatible_services
            ]
        return result

    @property
    def fingerprint(self) -> str:
        return content_hash(self.to_dict())

    def rule(self, provider: str, model: str, role: str | None = None) -> RateRule:
        matches = [r for r in self.rules if r.provider == provider and r.model == model]
        if not matches:
            matches = [r for r in self.rules if r.provider == provider and r.model == "*"]
        if not matches or (role is not None and role not in matches[0].roles):
            raise ScopeDeniedError(
                "This provider/model/role is not enabled by the operator policy."
            )
        return matches[0]

    def authorize(self, request: ProviderRequest) -> None:
        if request.output_spec is not None:
            from potbot.models.reasoning_schema import ReasoningOutputSpec

            if not isinstance(request.output_spec, ReasoningOutputSpec):
                raise ScopeDeniedError("Structured output requires a trusted Potbot role schema.")
        if request.selection.provider != OLLAMA_CPU_PROVIDER and not self.allow_prompt_disclosure:
            raise ScopeDeniedError("Hosted prompt disclosure is disabled by the operator policy.")
        rule = self.rule(request.selection.provider, request.selection.model)
        if request.ollama_manifest_sha256 != rule.ollama_manifest_sha256:
            raise ScopeDeniedError("The local model pin differs from the operator policy.")
        if rule.local_variant is not None:
            self.verify_local_variant(request.selection.model, request.ollama_manifest_sha256)
        expected = ProviderSelection(
            request.selection.provider, request.selection.model, rule.protocol
        )
        if request.selection.protocol != expected.protocol:
            raise ScopeDeniedError("The hosted protocol does not match the operator policy.")
        if (
            len(request.disclosure_bytes) > self.max_prompt_bytes
            or request.max_output_tokens > self.max_output_tokens
            or request.timeout_seconds > self.max_timeout_seconds
        ):
            raise ScopeDeniedError("The hosted request exceeds the operator policy limits.")

    def request(
        self,
        selection: dict[str, str],
        value: dict[str, Any],
        *,
        output_spec: ReasoningOutputSpec | None = None,
        legacy_qwen_packet: bool = False,
    ) -> tuple[ProviderRequest, int, RateRule]:
        if (
            not isinstance(selection, dict)
            or set(selection) != {"provider", "model", "role"}
            or any(not isinstance(item, str) for item in selection.values())
            or not isinstance(value, dict)
        ):
            raise InvalidInputError(
                "Hosted generation requires a typed selection and input object."
            )
        fields = {
            "prompt",
            "system",
            "max_output_tokens",
            "timeout_seconds",
            "temperature",
            "top_p",
            "seed",
            "input_token_allowance",
        }
        if set(value) - fields or "prompt" not in value:
            raise InvalidInputError("Hosted generation input has unsupported fields.")
        rule = self.rule(selection["provider"], selection["model"], selection["role"])
        request = ProviderRequest(
            ProviderSelection(selection["provider"], selection["model"], rule.protocol),
            prompt=value["prompt"],
            system=value.get("system", ""),
            max_output_tokens=value.get("max_output_tokens", 2048),
            timeout_seconds=value.get("timeout_seconds", 60),
            temperature=value.get("temperature"),
            top_p=value.get("top_p"),
            seed=value.get("seed"),
            response_format="json_schema" if output_spec is not None else "text",
            output_spec=output_spec,
            ollama_manifest_sha256=rule.ollama_manifest_sha256,
        )
        if request.selection.provider == OLLAMA_CPU_PROVIDER and not legacy_qwen_packet:
            prompt = compact_qwen_packet(request.selection.model, request.prompt)
            if prompt != request.prompt:
                request = replace(request, prompt=prompt)
        self.authorize(request)
        # Provider tokenizers and hidden template overhead are unavailable here.
        # This conservative byte-based admission estimate is labelled as such;
        # reported overruns remain charged and exhaust the task when necessary.
        estimate = len(request.disclosure_bytes) + 1024
        allowance = _integer(
            value.get("input_token_allowance", estimate),
            "Input token allowance",
            estimate,
            16 * 1024 * 1024,
        )
        if rule.charge(allowance, request.max_output_tokens) > self.max_cost_microunits:
            raise ScopeDeniedError(
                "The hosted request exceeds the configured per-call cost ceiling."
            )
        return request, allowance, rule

    @staticmethod
    def usage_amounts(usage: ProviderUsage, rule: RateRule, elapsed_ms: int) -> dict[str, int]:
        return {
            "calls": 1,
            "tokens": usage.total_tokens,
            "inference_ms": elapsed_ms,
            "money_microunits": rule.charge(
                usage.input_tokens, usage.output_tokens, total_tokens=usage.total_tokens
            ),
        }
