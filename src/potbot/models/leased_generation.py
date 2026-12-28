"""Managed model generation participant bound to one exact node requirement.

No request can use the private same-socket generation exchange without acquiring
and consuming a durable placement lease. Service assembly supplies the actual
router's explicit role/difficulty and qualified floor spec. The ordinary
provider policy, model request limits and output validation still apply.
"""

from __future__ import annotations

import hmac
import json
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.owner_bound_transport import WindowsOwnerTransport
from potbot.models.placement_coordinator import PlacementCoordinator, PlacementLease, PlacementSpec
from potbot.models.providers.contracts import (
    ProviderAPIError,
    ProviderCompleted,
    ProviderEvent,
    ProviderRequest,
    ProviderTextDelta,
)
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body, parse_ollama_cpu_completion


class ManagedGenerationParticipant:
    """Explicit opt-in adapter for actual managed route execution, not discovery."""

    def __init__(
        self,
        coordinator: PlacementCoordinator,
        transport: WindowsOwnerTransport,
        authorize: Callable[[ProviderRequest], None],
        switch_candidates: Callable[[PlacementSpec], Sequence[PlacementSpec]] | None = None,
    ):
        self.coordinator = coordinator
        self.transport = transport
        self.authorize = authorize
        self.switch_candidates = switch_candidates

    @staticmethod
    def _match(spec: PlacementSpec, request: ProviderRequest) -> None:
        if (
            request.selection.provider != "ollama"
            or request.selection.protocol != "ollama_chat"
            or request.selection.model != spec.model
            or request.ollama_manifest_sha256 != spec.manifest
        ):
            raise ProviderAPIError("managed_placement_request_mismatch", dispatched=False)

    def check_access(self, spec: PlacementSpec, request: ProviderRequest) -> None:
        """Read-only exact grant/receipt check; never load through catalogue or UI."""
        self._match(spec, request)
        self.authorize(request)
        if self.coordinator.authority.permitted(spec) is not True:
            raise ProviderAPIError("managed_placement_not_qualified", dispatched=False)

    @staticmethod
    def _binding(lease: PlacementLease, request: ProviderRequest) -> str:
        # Retain only a keyed fingerprint, never request text or an unsalted
        # hash of it. The scoped, random lease token is local private state.
        return hmac.digest(
            bytes.fromhex(lease.token),
            (lease.scope + request.fingerprint).encode("ascii"),
            "sha256",
        ).hex()

    def _settle(
        self, spec: PlacementSpec, lease: PlacementLease, binding: str, *, marked: bool, status: str
    ) -> None:
        """Bounded settlement retry only for a busy cooperative mutex, never inference."""
        deadline = time.monotonic() + 60
        delay = 0.1
        while True:
            try:
                if marked:
                    self.coordinator.settle_dispatch(spec, lease, binding, status)
                else:
                    # No dispatch receipt and no user bytes: release only the
                    # exact acquired lease after normal owner/residency checks.
                    self.coordinator.finish(spec, lease, terminal=True)
                return
            except ProbeDeferred as error:
                if str(error) != "gpu_reservation_busy" or time.monotonic() >= deadline:
                    raise
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
                delay = min(2, delay * 2)

    def events(
        self,
        spec: PlacementSpec,
        request: ProviderRequest,
        cancelled: Callable[[], bool],
        *,
        before_dispatch: Callable[[], None] | None = None,
        before_load: Callable[[], None] | None = None,
        on_deployment: Callable[[dict[str, Any], bool], None] | None = None,
    ) -> Iterator[ProviderEvent]:
        self._match(spec, request)
        self.authorize(request)
        body = ollama_cpu_chat_body(request, spec.runner, spec.profile)
        if cancelled():
            raise ProviderAPIError("cancelled", dispatched=False)
        lease = None
        binding = ""
        marked = attempted = settled = False
        try:
            if (
                self.switch_candidates is not None
                and self.coordinator.authority.permitted(spec) is True
            ):
                candidates = self.switch_candidates(spec)
                if len(candidates) > 128:
                    raise ProbeDeferred("placement_switch_candidate_limit")
                for old in candidates:
                    if cancelled():
                        raise ProviderAPIError("cancelled", dispatched=False)
                    if old.identity != spec.identity:
                        self.coordinator.unload_idle(old, switch_to=spec)
            lease = self.coordinator.acquire(spec, before_load=before_load)
            binding = self._binding(lease, request)
            pin = self.transport.current_pin(spec.runner)
            if pin is None or pin.identity != lease.owner:
                raise ProbeDeferred("placement_owner_unverified")
            payload = json.dumps(
                body, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
            wire_binding = hmac.digest(bytes.fromhex(lease.token), payload, "sha256").hex()

            def guard() -> None:
                nonlocal marked
                if cancelled():
                    raise ProviderAPIError("cancelled", dispatched=False)
                self.authorize(request)
                assert lease is not None
                self.coordinator.begin_dispatch(spec, lease, binding, wire_binding=wire_binding)
                marked = True
                if before_dispatch is not None:
                    before_dispatch()

            def sent() -> None:
                nonlocal attempted
                attempted = True

            broker_generation = getattr(self.transport, "generation_exchange", None)
            deadline = time.monotonic() + request.timeout_seconds
            maximum = request.max_response_bytes * 4 + 65536
            if self.coordinator.require_broker and broker_generation is not None:
                result = broker_generation(
                    spec,
                    lease,
                    binding,
                    payload,
                    deadline=deadline,
                    maximum=maximum,
                    before_send=guard,
                    on_attempt=sent,
                    cancelled=cancelled,
                )
            elif self.coordinator.require_broker:
                raise ProbeDeferred("placement_broker_required")
            else:
                result = self.transport._exchange(
                    pin,
                    "POST",
                    "/api/chat",
                    payload,
                    deadline,
                    maximum,
                    before_send=guard,
                    on_attempt=sent,
                    cancelled=cancelled,
                )
            text, reason, usage = parse_ollama_cpu_completion(request, result, spec.profile)
            sample = None
            if on_deployment is not None:
                rows = self.transport.request(
                    spec.runner,
                    lease.owner,
                    "GET",
                    "/api/ps",
                    data=None,
                    deadline=time.monotonic() + 10,
                    maximum=256 * 1024,
                ).get("models")
                if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict):
                    sample = capture_ollama_deployment("sha256:" + spec.manifest, result, rows[0])
            self._settle(spec, lease, binding, marked=marked, status="terminal")
            settled = True
            if sample is not None and on_deployment is not None:
                on_deployment(sample.to_dict(), lease.preloaded)
            if text:
                yield ProviderTextDelta(text)
            yield ProviderCompleted(reason, usage, request.selection.model)
        except BaseException as error:
            if lease is not None and not settled:
                try:
                    self._settle(
                        spec,
                        lease,
                        binding,
                        marked=marked,
                        status="uncertain" if attempted else "unsent",
                    )
                except Exception:
                    # A durable active/dispatching/uncertain row remains fenced.
                    pass
            if isinstance(error, (GeneratorExit, KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(error, ProviderAPIError) and error.dispatched == attempted:
                raise
            raise ProviderAPIError(
                "managed_local_generation_unconfirmed", dispatched=attempted
            ) from error
