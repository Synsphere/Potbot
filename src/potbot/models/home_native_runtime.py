"""Host-owned, one-operation creator-qualified native runtime.

No discovery/adoption, arbitrary local URL, grant, or operator qualification.
The one owned process is unloaded even for unused observation or failed
completion. A prior unsettled durable intent is never replayed.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from collections.abc import Callable
from typing import Any

from potbot.controller.home_creator_route import (
    NativeFactLease,
    ObservedNativeOwner,
    SettledNativeFact,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import OperationCancelledError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.evaluation.home_direct_signing import _publish
from potbot.evaluation.publisher_release_catalogue import SCOPE, load_bundled_creator_quality
from potbot.models.frontend_owner_pin import FrontendOwnerResolver
from potbot.models.home_native_completion import settle_owned_completion
from potbot.models.native_owner_session import (
    NativeOwnerConfig,
    NativeOwnerSession,
    NativeOwnerUnavailable,
    start_owned_native,
)


class ManagedCreatorNativeRuntime:
    """Single owned owner, single lease, exact actor and operation binding."""

    def __init__(
        self,
        config: NativeOwnerConfig,
        actor: WorkspaceContext,
        frontend_resolver: FrontendOwnerResolver | None = None,
        *,
        allow_qwen_dragon_memory_pressure: bool = False,
    ):
        self.config = config
        self.frontend_resolver = frontend_resolver
        self.allow_qwen_dragon_memory_pressure = allow_qwen_dragon_memory_pressure
        self.actor = actor
        self._lock = threading.RLock()
        self._session: NativeOwnerSession | None = None
        self._observation: ObservedNativeOwner | None = None
        self._profile: dict[str, Any] | None = None
        self._lease: NativeFactLease | None = None
        self._poisoned = False
        self._in_generation = False

    def observe(self, actor: WorkspaceContext) -> ObservedNativeOwner | None:
        with self._lock:
            if actor != self.actor or self._session is not None or self._poisoned:
                return None
            quality = load_bundled_creator_quality()
            if quality is None:
                return None
            profile = quality[0]["profile"]
            try:
                session = (
                    start_owned_native(
                        self.config,
                        profile,
                        frontend_resolver=self.frontend_resolver,
                        allow_qwen_dragon_memory_pressure=self.allow_qwen_dragon_memory_pressure,
                    )
                    if self.frontend_resolver is not None or self.allow_qwen_dragon_memory_pressure
                    else start_owned_native(self.config, profile)
                )
            except NativeOwnerUnavailable:
                return None
            try:
                observation = ObservedNativeOwner(
                    receipts.process_identity(profile, session.descriptor),
                    canonical_json(profile),
                    True,
                )
                self._profile, self._session, self._observation = profile, session, observation
                return observation
            except BaseException:
                session.close()
                raise

    def _stop(self) -> None:
        """Retain a poisoned owner reference if cleanup is not confirmed."""
        if self._session is not None:
            try:
                self._session.close()
            except BaseException:
                self._poisoned = True
                raise
        self._session = None
        self._profile = None
        self._observation = None
        self._lease = None

    def release_observation(self, actor: WorkspaceContext, owner: ObservedNativeOwner) -> None:
        with self._lock:
            if actor == self.actor and owner is self._observation and not self._in_generation:
                self._stop()

    def admit(
        self,
        actor: WorkspaceContext,
        owner: ObservedNativeOwner,
        *,
        operation_id: str,
        profile_sha256: str,
        source_sha256: str,
        wire_sha256: str,
        scope: str,
        difficulty: str,
    ) -> NativeFactLease | None:
        with self._lock:
            if (
                actor != self.actor
                or owner is not self._observation
                or self._lease is not None
                or self._session is None
                or self._profile is None
                or self._poisoned
                or scope != SCOPE
                or difficulty != "standard"
                or profile_sha256 != content_hash(self._profile)
                or not operation_id
                or len(operation_id) > 256
                or any(
                    not isinstance(v, str)
                    or len(v) != 64
                    or any(c not in "0123456789abcdef" for c in v)
                    for v in (source_sha256, wire_sha256)
                )
            ):
                return None
            self._session.guard()
            lease = NativeFactLease(
                actor,
                operation_id,
                owner.owner_identity_sha256,
                profile_sha256,
                source_sha256,
                wire_sha256,
                scope,
                difficulty,
                secrets.token_hex(32),
            )
            self._lease = lease
            return lease

    def cancel_unstarted(self, lease: NativeFactLease) -> bool:
        with self._lock:
            if self._lease != lease or self._in_generation:
                return False
            self._stop()
            return True

    def generate(
        self,
        lease: NativeFactLease,
        wire_json: str,
        *,
        cancelled: Callable[[], bool] | None,
    ) -> SettledNativeFact:
        with self._lock:
            if (
                self._lease != lease
                or self._session is None
                or self._profile is None
                or self._poisoned
                or self._in_generation
                or hashlib.sha256(wire_json.encode()).hexdigest() != lease.wire_sha256
            ):
                raise StateMismatchError("No exact active native Home lease")
            session, profile = self._session, self._profile
            self._in_generation = True
            # Stable operation name prevents replay even across service restarts.
            operation = content_hash(
                {
                    "workspace": str(lease.actor.workspace_id),
                    "principal": str(lease.actor.principal_id),
                    "operation": lease.operation_id,
                }
            )
            directory = self.config.private_root / ("operation-" + operation)
            try:
                directory.mkdir(mode=0o700, exist_ok=False)
                _publish(
                    directory / "admission.json",
                    {
                        "schema": "potbot.home-live-native-admission/1",
                        "operation_sha256": operation,
                        "admission_id": lease.admission_id,
                        "owner_identity_sha256": lease.owner_identity_sha256,
                        "profile_sha256": lease.profile_sha256,
                        "source_sha256": lease.source_sha256,
                        "wire_sha256": lease.wire_sha256,
                        "scope": lease.scope,
                        "difficulty": lease.difficulty,
                        "native_resource_policy": getattr(session, "resource_policy", "normal"),
                        "actual_cold_resources": getattr(session, "cold_resource_snapshot", None),
                        "actual_resident_resources": getattr(
                            session, "resident_resource_snapshot", None
                        ),
                    },
                )
                result = settle_owned_completion(
                    lease,
                    wire_json,
                    profile=profile,
                    descriptor=session.descriptor,
                    runtime_environment=session.runtime_environment,
                    binary=session.binary,
                    startup_trace=session.startup_trace,
                    log=session.native_log,
                    journal_directory=directory,
                    guard=session.guard,
                    cancelled=cancelled,
                )
                return result
            except OperationCancelledError:
                raise
            except Exception as error:
                # Preserve any intent and terminal; never try again on this
                # incarnation or reinterpret uncertainty as deterministic answer.
                # Do not return raw native output or filesystem details to caller.
                raise StateMismatchError("Managed native Home completion did not settle") from error
            finally:
                self._in_generation = False
                self._stop()
