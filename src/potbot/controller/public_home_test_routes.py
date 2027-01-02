"""Request-local, metadata-only qualified hosted route discovery for public Home tests."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from potbot.controller.public_home_test_scope import PublicHomeTestScope
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.model_specialization import NODE_SPECIALIZATION
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_discovery import connection_id
from potbot.evaluation.routing_evidence import Candidate, Evidence, ranked_choices
from potbot.evaluation.routing_native_receipts import load_native_quality
from potbot.evaluation.routing_portable_receipts import load_portable_quality
from potbot.evaluation.routing_probes import difficulty
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers import is_known_non_text_model


class ScopedPublicHomeRoutes:
    """Use the canonical live score/evidence implementation, never reserve a probe.

    Construct only after the authenticated operator has bound the exact task and
    private browser grant. This directory is request-local. Ordinary routing
    discovery and its mutable global cache are not altered.
    """

    def __init__(
        self,
        scope: PublicHomeTestScope,
        base: HostedPolicy,
        directory: HostedModelDirectory,
        evidence: Evidence,
        policy_path: Path,
        *,
        current: Callable[[], bool],
    ) -> None:
        confined = scope.confined_policy(base)
        if directory.policy.fingerprint != confined.fingerprint or not callable(current):
            raise ScopeDeniedError("Scoped public catalogue does not match confined policy")
        if (
            evidence.context != scope.actor
            or not evidence.settings.enabled
            or not evidence.settings.specialized_routing
        ):
            raise ScopeDeniedError("Current workspace routing evidence is unavailable")
        self.scope, self.base, self.directory = scope, base, directory
        self.evidence, self.policy_path, self.current = evidence, policy_path, current
        self._candidates: list[Candidate] = []
        self._records: dict[tuple[str, str], dict[str, Any]] = {}

    def _check(self) -> None:
        if not self.current() or time.time() >= self.scope.expires_unix:
            raise ScopeDeniedError("Scoped public route or consent changed")

    def _connection(self, provider: str) -> str:
        return connection_id(
            provider, self.directory.credentials.resolve("secret://providers/" + provider)
        )

    def refresh(self) -> None:
        self._check()
        allowed = {(r.provider, r.model) for r in self.scope.routes}
        found: list[Candidate] = []
        records: dict[tuple[str, str], dict[str, Any]] = {}
        for provider in sorted({p for p, _ in allowed}):
            self._check()
            if not self.directory.credentials.configured(provider):
                continue
            connection = self._connection(provider)
            if not self.evidence.confirmed(provider, connection):
                continue
            listing = self.directory.discover(self.scope.actor, provider)
            if connection != self._connection(provider):
                raise ScopeDeniedError("Provider connection changed during scoped discovery")
            for record in listing["models"]:
                model = record["model"]
                if (
                    (provider, model) not in allowed
                    or record["provider"] != provider
                    or not record.get("generation_enabled")
                    or record.get("text_generation") is False
                    or is_known_non_text_model(model)
                ):
                    continue
                rule = self.directory.policy.rule(provider, model)
                if (
                    rule.model != model
                    or rule.input_microunits_per_million
                    or rule.output_microunits_per_million
                ):
                    continue
                service = next(
                    (
                        x.to_dict()
                        for x in self.directory.policy.compatible_services
                        if x.id == provider
                    ),
                    None,
                )
                profile = content_hash([record["protocol"], service])
                if not any(
                    r.provider == provider
                    and r.model == model
                    and r.profile_sha256 == profile
                    and r.connection_sha256 == connection
                    for r in self.scope.routes
                ):
                    continue
                candidate = Candidate(provider, model, connection, rule.roles, profile=profile)
                found.append(candidate)
                records[(provider, model)] = record
        self._check()
        self._candidates, self._records = found, records

    def select(self, node_role: str, query: str) -> list[dict[str, Any]]:
        self._check()
        specialization = NODE_SPECIALIZATION[node_role]
        level = difficulty(query)
        qualified: list[dict[str, Any]] = []
        candidates = [x for x in self._candidates if x.revision == self._connection(x.provider)]
        if not candidates:
            return []
        portable, _ = load_portable_quality(
            self.policy_path.with_name("portable-quality"),
            self.scope.actor,
            candidates,
            self.evidence.settings,
        )
        native, _ = load_native_quality(
            self.policy_path.with_name("native-quality"),
            self.scope.actor,
            candidates,
            self.evidence.settings,
            self.directory.policy,
        )
        portable.update(native)
        scores, attempt = self.evidence.inspect(candidates, reserve=False, portable=portable)
        if attempt is not None:
            raise ScopeDeniedError("Scoped route discovery cannot reserve inference")
        eligible = [
            score
            for score in scores
            if score.role == specialization
            and score.level == level
            and score.model.granted
            and score.status == "qualified"
            and (
                not score.uses_portable
                or (score.portable_quality is not None and score.portable_quality.current())
            )
        ]
        for score, _ in ranked_choices(eligible):
            model = score.model
            record = self._records[(model.provider, model.name)]
            route = {
                **record,
                "roles": [specialization],
                "_benchmark_connection": model.revision,
                "_qualified_hosted_route": {
                    "specialization": specialization,
                    "difficulty": level,
                    "profile_sha256": model.profile,
                },
            }
            if self.scope.permits(route, node_role, self.base):
                qualified.append(route)
        self._check()
        return qualified[:8]
