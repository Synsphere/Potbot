"""Potbot host adapter; the remote provider transport lives in its own library."""

from __future__ import annotations

import time as time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from flowproviders.client import (
    MAX_CATALOG_BYTES as MAX_CATALOG_BYTES,
)
from flowproviders.client import (
    MAX_EVENT_BYTES as MAX_EVENT_BYTES,
)
from flowproviders.client import (
    MAX_EVENTS as MAX_EVENTS,
)
from flowproviders.client import (
    MAX_MODELS as MAX_MODELS,
)
from flowproviders.client import (
    HostedProviderClient as RemoteProviderClient,
)
from flowproviders.client import (
    _catalog_model as _catalog_model,
)
from flowproviders.client import (
    _identifier as _identifier,
)
from flowproviders.client import (
    _limit as _limit,
)
from flowproviders.client import (
    _sse as _sse,
)
from flowproviders.contracts import ProviderAPIError, ProviderEvent, ProviderRequest

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.providers.ollama_cpu import check_ollama_model, ollama_cpu_events

if TYPE_CHECKING:
    from potbot.models.leased_generation import ManagedGenerationParticipant
    from potbot.models.placement_coordinator import PlacementSpec


class HostedProviderClient(RemoteProviderClient):
    """Use Potbot's pinned local runners and delegate hosted protocols."""

    def __init__(
        self,
        *args: Any,
        local_runner: Callable[[str], LocalOllamaRunner] | None = None,
        local_generation: Callable[[str], LocalGenerationProfile | None] | None = None,
        verify_local_variant: Callable[[str, str | None], None] | None = None,
        managed_participant: ManagedGenerationParticipant | None = None,
        placement_spec_for: Callable[[ProviderRequest], PlacementSpec | None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._local_runner = local_runner or (lambda _model: DEFAULT_OLLAMA_RUNNER)

        self._verify_local_variant = verify_local_variant
        self._local_generation = local_generation or (lambda _model: None)
        if (managed_participant is None) != (placement_spec_for is None):
            raise InvalidInputError(
                "Managed generation requires an explicit placement requirement resolver"
            )
        self._managed_participant = managed_participant
        self._placement_spec_for = placement_spec_for

    def _placement_spec(self, request: ProviderRequest) -> PlacementSpec:
        spec = self._placement_spec_for(request) if self._placement_spec_for is not None else None
        if (
            spec is None
            or spec.runner != self._local_runner(request.selection.model)
            or spec.profile != self._local_generation(request.selection.model)
        ):
            raise ProviderAPIError("managed_placement_requirement_missing", dispatched=False)
        return spec

    def _check_variant(self, request: ProviderRequest) -> None:
        if self._verify_local_variant is None:
            return
        try:
            self._verify_local_variant(request.selection.model, request.ollama_manifest_sha256)
        except DomainError as error:
            raise ProviderAPIError("unverified_local_model_variant", dispatched=False) from error

    def _check_local_model(self, request: ProviderRequest) -> None:
        self._check_variant(request)
        if self._managed_participant is not None:
            self._managed_participant.check_access(self._placement_spec(request), request)
            return
        from potbot.models.placement_runtime import strict_required

        if strict_required():
            raise ProviderAPIError("managed_placement_broker_required", dispatched=False)
        check_ollama_model(
            self._client, request, runner=self._local_runner(request.selection.model)
        )

    def _local_events(
        self,
        request: ProviderRequest,
        cancelled: Callable[[], bool],
        *,
        before_dispatch: Callable[[], None] | None = None,
        before_load: Callable[[], None] | None = None,
        on_deployment: Callable[[dict[str, Any], bool], None] | None = None,
    ) -> Iterator[ProviderEvent]:
        self._check_variant(request)

        def guard_dispatch() -> None:
            self._check_variant(request)
            if before_dispatch is not None:
                before_dispatch()

        if self._managed_participant is not None:
            return self._managed_participant.events(
                self._placement_spec(request),
                request,
                cancelled,
                before_dispatch=guard_dispatch,
                before_load=before_load,
                on_deployment=on_deployment,
            )
        return ollama_cpu_events(
            self._client,
            request,
            cancelled,
            before_dispatch=guard_dispatch,
            before_load=before_load,
            on_deployment=on_deployment,
            runner=self._local_runner(request.selection.model),
            profile=self._local_generation(request.selection.model),
        )
