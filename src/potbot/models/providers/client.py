"""Potbot host adapter; the remote provider transport lives in its own library."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from flowproviders.client import (
    MAX_CATALOG_BYTES as MAX_CATALOG_BYTES,
    MAX_EVENT_BYTES as MAX_EVENT_BYTES,
    MAX_EVENTS as MAX_EVENTS,
    MAX_MODELS as MAX_MODELS,
    HostedProviderClient as RemoteProviderClient,
    _catalog_model as _catalog_model,
    _identifier as _identifier,
    _limit as _limit,
    _sse as _sse,
    time as time,
)
from flowproviders.contracts import ProviderEvent, ProviderRequest

from potbot.models.providers.ollama_cpu import check_ollama_model, ollama_cpu_events


class HostedProviderClient(RemoteProviderClient):
    """Preserve the pinned local CPU route and its Potbot telemetry hooks."""

    def _check_local_model(self, request: ProviderRequest) -> None:
        check_ollama_model(self._client, request)

    def _local_events(
        self,
        request: ProviderRequest,
        cancelled: Callable[[], bool],
        *,
        before_dispatch: Callable[[], None] | None = None,
        before_load: Callable[[], None] | None = None,
        on_deployment: Callable[[dict[str, Any], bool], None] | None = None,
    ) -> Iterator[ProviderEvent]:
        return ollama_cpu_events(
            self._client,
            request,
            cancelled,
            before_dispatch=before_dispatch,
            before_load=before_load,
            on_deployment=on_deployment,
        )
