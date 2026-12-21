"""Potbot host adapter; the remote provider transport lives in its own library."""

from __future__ import annotations

import time as time
from collections.abc import Callable, Iterator
from typing import Any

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
from flowproviders.contracts import ProviderEvent, ProviderRequest

from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.providers.ollama_cpu import check_ollama_model, ollama_cpu_events


class HostedProviderClient(RemoteProviderClient):
    """Use Potbot's pinned local runners and delegate hosted protocols."""

    def __init__(
        self,
        *args: Any,
        local_runner: Callable[[str], LocalOllamaRunner] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._local_runner = local_runner or (lambda _model: DEFAULT_OLLAMA_RUNNER)

    def _check_local_model(self, request: ProviderRequest) -> None:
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
        return ollama_cpu_events(
            self._client,
            request,
            cancelled,
            before_dispatch=before_dispatch,
            before_load=before_load,
            on_deployment=on_deployment,
            runner=self._local_runner(request.selection.model),
        )
