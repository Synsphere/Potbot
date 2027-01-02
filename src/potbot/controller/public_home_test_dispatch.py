"""Private composition for a single authenticated public Home browser test."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import copy
from typing import Any
from uuid import uuid4

from potbot.api.automatic_routing import AutomaticRouting
from potbot.api.observability import EventLogger
from potbot.api.openai_compat import FinalAnswer, OpenAICompatibility
from potbot.controller.public_home_test_routes import ScopedPublicHomeRoutes
from potbot.controller.public_home_test_scope import RESEARCH_PURPOSE, PublicHomeTestScope
from potbot.controller.reasoning_investigation import EvidenceGateway, ReasoningInvestigator
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.providers import HostedProviderClient, ProviderCompleted


class ExactScopedClient:
    """Fence ambiguous terminal identity/usage before the ordinary API reports success."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def stream(self, request: Any, invocation: Any, *, cancelled: Any = None) -> Any:
        completed = False
        for event in self.client.stream(request, invocation, cancelled=cancelled):
            if isinstance(event, ProviderCompleted):
                if (
                    completed
                    or event.model != request.selection.model
                    or event.usage is None
                    or event.finish_reason != "stop"
                ):
                    raise ScopeDeniedError(
                        "Exact hosted model completion identity or usage unavailable"
                    )
                completed = True
            yield event
        if not completed:
            raise ScopeDeniedError("Exact hosted model completion was not observed")

    def close(self) -> None:
        self.client.close()


class ScopedPublicHomeDispatcher:
    """Separate request-local policy, directory, graph and transport.

    Operator-only construction. This is never the ordinary Home default.
    """

    def __init__(
        self,
        automatic: AutomaticRouting,
        investigator: ReasoningInvestigator,
        log: EventLogger,
        *,
        client_factory: Callable[..., Any] = HostedProviderClient,
        research_gateway_factory: Callable[[WorkspaceContext, str, str], EvidenceGateway]
        | None = None,
    ) -> None:
        if investigator.gateway_factory is None and research_gateway_factory is None:
            raise ScopeDeniedError("Prepared native public evidence loader is required")
        self.automatic, self.investigator, self.log = automatic, investigator, log
        self.client_factory = client_factory
        self.research_gateway_factory = research_gateway_factory

    def _prepared(
        self, context: WorkspaceContext, options: dict[str, Any], run_id: str
    ) -> tuple[EvidenceGateway, PublicHomeTestScope]:
        factory = self.investigator.gateway_factory
        if not self.automatic._current():
            raise ScopeDeniedError("Current scoped Home service is unavailable")
        gateway = EvidenceGateway()
        if self.research_gateway_factory is not None:
            candidate = self.research_gateway_factory(context, run_id, options["prompt"])
            if candidate.public_test_scope is not None and str(
                candidate.public_test_scope.grant_id
            ) == options.get("potbot_public_test_grant"):
                gateway = candidate
        if gateway.public_test_scope is None and factory is not None:
            gateway = factory(context, run_id, options["prompt"])
        scope = gateway.public_test_scope
        if scope is None or not gateway.public_test_current():
            raise ScopeDeniedError("Prepared native public Home test grant is unavailable")
        scope.validate_run(
            context, options["prompt"], options["system"], options, self.automatic.directory.policy
        )
        return gateway, scope

    def preflight(self, context: WorkspaceContext, options: dict[str, Any]) -> None:
        self._prepared(context, options, uuid4().hex)

    def __call__(
        self,
        context: WorkspaceContext,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        operation_id: str,
        cancelled: Callable[[], bool] | None,
    ) -> FinalAnswer:
        gateway, scope = self._prepared(context, options, operation_id)
        base = self.automatic.directory.policy
        confined = scope.confined_policy(base)
        directory = HostedModelDirectory(
            self.automatic.directory.database,
            confined,
            self.automatic.directory.credentials,
        )

        def current() -> bool:
            return self.automatic._current() and gateway.public_test_current()

        routes = ScopedPublicHomeRoutes(
            scope,
            base,
            directory,
            self.automatic.evidence,
            self.automatic.policy_path,
            current=current,
        )
        routes.refresh()
        initial = routes.select("hypothesis_generator", options["prompt"])
        if not initial:
            raise CapabilityUnavailableError(
                "Exact scoped hosted reasoning qualification unavailable"
            )
        transport = OpenAICompatibility(
            directory.catalog,
            confined,
            directory.credentials,
            log=self.log,
            client_factory=lambda *a, **k: ExactScopedClient(self.client_factory(*a, **k)),
            defer_interactive_publication=scope.purpose == RESEARCH_PURPOSE,
        )
        graph = copy(self.investigator)
        graph.gateway_factory = lambda actor, run_id, task: gateway

        def route_node(role: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
            return routes.select(
                role,
                options["prompt"] + "\n" + json.dumps(payload, ensure_ascii=False, sort_keys=True),
            )

        def invoke(
            candidate: dict[str, Any],
            system: str,
            prompt: str,
            node_options: dict[str, Any],
            emit: Callable[[str], None],
            run_id: str,
            stop: Callable[[], bool] | None,
        ) -> tuple[str, dict[str, int], str]:
            role = node_options.get("_reasoning_role")
            if (
                not current()
                or not isinstance(role, str)
                or not scope.permits(candidate, role, base, options=node_options)
            ):
                raise ScopeDeniedError("Scoped public Home model dispatch authorization changed")
            return transport._invoke(candidate, system, prompt, node_options, emit, run_id, stop)

        result = graph.run(
            context=context,
            run_id=operation_id,
            task=options["prompt"],
            system=options["system"],
            models=initial,
            options=options,
            invoke=invoke,
            on_text=on_text,
            emit=self.log.emit,
            cancelled=cancelled,
            route_node=route_node,
        )
        return FinalAnswer(
            result.text, result.usage, result.finish_reason, result.provider, result.invocations
        )
