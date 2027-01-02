"""Operator-bound public/synthetic Home test disclosure, not a qualification grant."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.model_specialization import NODE_SPECIALIZATION
from potbot.domain.serialization import content_hash
from potbot.models.hosted_policy import HostedPolicy

_SCHEMA = "potbot-public-home-test/v1"
BROWSER_PURPOSE = "browser_public_observation"
RESEARCH_PURPOSE = "research_public_citations"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ROLES = {"reasoning", "evaluation", "research", "synthesis"}
_REQUIRED_BROWSER_ROLES = {"reasoning", "evaluation", "synthesis"}
_LEVELS = {"simple", "standard", "complex"}


def _sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


@dataclass(frozen=True)
class PublicHomeRoute:
    provider: str
    model: str
    specialization: str
    difficulty: str
    profile_sha256: str
    connection_sha256: str
    protocol: str
    response_format: str


@dataclass(frozen=True)
class PublicHomeTestScope:
    """Exact operator-reviewed route allowlist. Normal router qualification still required."""

    grant_id: UUID
    actor: WorkspaceContext
    task_sha256: str
    expires_unix: int
    policy_sha256: str
    max_invocations: int
    max_output_tokens: int
    routes: tuple[PublicHomeRoute, ...]
    purpose: str = BROWSER_PURPOSE
    citation_grants_sha256: str | None = None

    @classmethod
    def parse(
        cls,
        raw: Any,
        actor: WorkspaceContext,
        grant_id: UUID,
        task_sha256: str,
        expires_unix: int,
        *,
        expected_purpose: str = BROWSER_PURPOSE,
    ) -> PublicHomeTestScope:
        from potbot.models.providers.contracts import (
            allowed_protocols,
            model_name,
            provider_name,
        )

        try:
            if (
                not isinstance(raw, dict)
                or expected_purpose not in {BROWSER_PURPOSE, RESEARCH_PURPOSE}
                or set(raw)
                != (
                    {
                        "schema",
                        "purpose",
                        "confirm_public_synthetic",
                        "io_profile",
                        "policy_sha256",
                        "max_invocations",
                        "max_output_tokens",
                        "routes",
                    }
                    | (
                        {"citation_grants_sha256"}
                        if expected_purpose == RESEARCH_PURPOSE
                        else set()
                    )
                )
                or raw["schema"] != _SCHEMA
                or raw["purpose"] != expected_purpose
                or (
                    expected_purpose == RESEARCH_PURPOSE
                    and not _sha(raw.get("citation_grants_sha256"))
                )
                or raw["confirm_public_synthetic"] is not True
                or raw["io_profile"] != "raw-v1"
                or not _sha(raw["policy_sha256"])
                or not _sha(task_sha256)
                or type(raw["max_invocations"]) is not int
                or not 1 <= raw["max_invocations"] <= 12
                or type(raw["max_output_tokens"]) is not int
                or not 16 <= raw["max_output_tokens"] <= 2048
                or not isinstance(raw["routes"], list)
                or not 3 <= len(raw["routes"]) <= 12
                or type(expires_unix) is not int
                or not time.time() < expires_unix <= time.time() + 300
            ):
                raise ValueError()
            routes = []
            for row in raw["routes"]:
                if (
                    not isinstance(row, dict)
                    or set(row)
                    != {
                        "provider",
                        "model",
                        "specialization",
                        "difficulty",
                        "profile_sha256",
                        "connection_sha256",
                        "protocol",
                        "response_format",
                    }
                    or provider_name(row["provider"]) != row["provider"]
                    or row["provider"] == "ollama"
                    or model_name(row["model"]) != row["model"]
                    or row["specialization"] not in _ROLES
                    or row["difficulty"] not in _LEVELS
                    or not _sha(row["profile_sha256"])
                    or not _sha(row["connection_sha256"])
                    or row["protocol"] not in allowed_protocols(row["provider"])
                    or row["response_format"]
                    != (
                        "json_object"
                        if row["specialization"] != "synthesis"
                        and row["provider"] in {"openai", "gemini"}
                        else "text"
                    )
                ):
                    raise ValueError()
                routes.append(PublicHomeRoute(**row))
            if len(set(routes)) != len(routes) or not _REQUIRED_BROWSER_ROLES.issubset(
                {r.specialization for r in routes}
            ):
                raise ValueError()
            return cls(
                grant_id,
                actor,
                task_sha256,
                expires_unix,
                raw["policy_sha256"],
                raw["max_invocations"],
                raw["max_output_tokens"],
                tuple(routes),
                expected_purpose,
                raw.get("citation_grants_sha256"),
            )
        except (ValueError, TypeError, KeyError, InvalidInputError, ScopeDeniedError):
            raise ScopeDeniedError("Exact public hosted Home test scope is invalid") from None

    @property
    def fingerprint(self) -> str:
        from dataclasses import asdict

        return content_hash(
            {
                "schema": _SCHEMA,
                "purpose": self.purpose,
                **(
                    {"citation_grants_sha256": self.citation_grants_sha256}
                    if self.purpose == RESEARCH_PURPOSE
                    else {}
                ),
                "grant_id": str(self.grant_id),
                "actor": [str(self.actor.workspace_id), str(self.actor.principal_id)],
                "task_sha256": self.task_sha256,
                "expires_unix": self.expires_unix,
                "policy_sha256": self.policy_sha256,
                "max_invocations": self.max_invocations,
                "max_output_tokens": self.max_output_tokens,
                "io_profile": "raw-v1",
                "routes": [asdict(route) for route in self.routes],
            }
        )

    def validate_run(
        self,
        actor: WorkspaceContext,
        task: str,
        system: str,
        options: dict[str, Any],
        policy: HostedPolicy | None,
    ) -> None:
        if (
            actor != self.actor
            or hashlib.sha256(task.encode()).hexdigest() != self.task_sha256
            or system
            or options.get("potbot_public_test_grant") != str(self.grant_id)
            or options.get("potbot_task_id") is not None
            or options.get("potbot_supplied_fact") is not None
            or options.get("temperature") is not None
            or options.get("top_p") is not None
            or options.get("max_output_tokens") != self.max_output_tokens
            or policy is None
            or policy.fingerprint != self.policy_sha256
            or time.time() >= self.expires_unix
        ):
            raise ScopeDeniedError("Public hosted Home test task or disclosure policy changed")

    def confined_policy(self, base: HostedPolicy) -> HostedPolicy:
        """Derive a request-local policy; never persist or expose it as a global policy.

        The scoped dispatcher still must validate run, one-use claim, live
        qualification and actual connection before passing this to transport.
        """
        if base.fingerprint != self.policy_sha256 or time.time() >= self.expires_unix:
            raise ScopeDeniedError("Public hosted test base policy changed")
        grouped: dict[tuple[str, str], set[str]] = {}
        for route in self.routes:
            rule = base.rule(route.provider, route.model, route.specialization)
            if (
                rule.model != route.model
                or rule.protocol != route.protocol
                or rule.input_microunits_per_million
                or rule.output_microunits_per_million
            ):
                raise ScopeDeniedError("Public hosted test requires an exact zero-cost rule")
            grouped.setdefault((route.provider, route.model), set()).add(route.specialization)
        rules = tuple(
            replace(base.rule(provider, model), roles=tuple(sorted(roles)))
            for (provider, model), roles in sorted(grouped.items())
        )
        if self.max_output_tokens > base.max_output_tokens or not rules:
            raise ScopeDeniedError("Public hosted test exceeds base policy limits")
        return replace(
            base,
            allow_prompt_disclosure=True,
            rules=rules,
            compatible_services=tuple(
                service
                for service in base.compatible_services
                if service.id in {route.provider for route in self.routes}
            ),
            max_output_tokens=self.max_output_tokens,
            max_cost_microunits=0,
        )

    def permits(
        self,
        candidate: dict[str, Any],
        node_role: str,
        policy: HostedPolicy | None,
        *,
        options: dict[str, Any] | None = None,
    ) -> bool:
        if (
            policy is None
            or policy.fingerprint != self.policy_sha256
            or time.time() >= self.expires_unix
        ):
            return False
        specialization = NODE_SPECIALIZATION.get(node_role)
        actual = candidate.get("_qualified_hosted_route")
        if (
            not isinstance(actual, dict)
            or set(actual) != {"specialization", "difficulty", "profile_sha256"}
            or actual["specialization"] != specialization
            or candidate.get("provider") == "ollama"
            or candidate.get("roles") != [specialization]
        ):
            return False
        for route in self.routes:
            if (
                candidate.get("provider") == route.provider
                and candidate.get("model") == route.model
                and candidate.get("protocol") == route.protocol
                and candidate.get("_benchmark_connection") == route.connection_sha256
                and actual
                == {
                    "specialization": route.specialization,
                    "difficulty": route.difficulty,
                    "profile_sha256": route.profile_sha256,
                }
            ):
                try:
                    rule = policy.rule(route.provider, route.model, route.specialization)
                    return (
                        rule.model == route.model
                        and rule.protocol == route.protocol
                        and rule.input_microunits_per_million == 0
                        and rule.output_microunits_per_million == 0
                        and (
                            options is None
                            or (
                                options.get("max_output_tokens") == self.max_output_tokens
                                and options.get("response_format", "text") == route.response_format
                                and options.get("temperature") is None
                                and options.get("top_p") is None
                            )
                        )
                    )
                except ScopeDeniedError:
                    return False
        return False
