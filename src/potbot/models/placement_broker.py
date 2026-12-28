"""Manager-side gated backend protocol and durable broker request custody.

A signed loopback owner alone is NOT exclusive workload custody. The native
loopback adapter below is metadata-only. A private backend must be separately
registered and proven isolated before any token-bound operation is forwarded.
"""

from __future__ import annotations

import hmac
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import OwnerPin, WindowsOwnerTransport, _body
from potbot.models.placement_coordinator import PlacementLease, PlacementSpec
from potbot.models.providers.ollama_cpu import _profile_options
from potbot.models.providers.protocols import parse_json


class OwnedBackend(Protocol):
    @property
    def kind(self) -> str: ...

    def current_pin(self, runner: LocalOllamaRunner) -> OwnerPin | None: ...

    def exclusive(self, pin: OwnerPin) -> bool:
        """Independently verified private runtime, no alternative request ingress."""
        ...

    def exchange(
        self,
        pin: OwnerPin,
        method: str,
        path: str,
        payload: bytes,
        *,
        deadline: float,
        maximum: int,
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]: ...


class ReadOnlyNativeBackend:
    """Existing bare Ollama listener: exact owner metadata, NO custody proof."""

    kind = "native_loopback_read_only"

    def __init__(self, transport: WindowsOwnerTransport):
        self.transport = transport

    def current_pin(self, runner: LocalOllamaRunner) -> OwnerPin | None:
        return self.transport.current_pin(runner)

    def exclusive(self, pin: OwnerPin) -> bool:
        return False

    def exchange(
        self,
        pin: OwnerPin,
        method: str,
        path: str,
        payload: bytes,
        *,
        deadline: float,
        maximum: int,
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        if method != "GET" or payload or cancelled():
            raise ProbeDeferred("placement_broker_backend_isolation_unproven")
        return self.transport.request(
            pin.runner, pin.identity, method, path, data=None, deadline=deadline, maximum=maximum
        )


@dataclass(frozen=True, slots=True)
class BrokerClaim:
    token_sha256: str
    kind: str
    owner: str
    port: int
    wire_binding: str


class ManagerOwnedBroker:
    """One-use durable request claims for a privately owned backend.

    The manager, not an arbitrary raw endpoint, owns the backend implementation
    and the claim ledger. The ledger must be the coordinator's private host
    ledger; callers cannot substitute a different path. A native bare Ollama
    listener can register only read-only state until isolation is proven.
    """

    def __init__(self, ledger: Path, backend: OwnedBackend):
        if not ledger.is_absolute() or ledger.resolve() != ledger or ledger.is_symlink():
            raise InvalidInputError("A canonical private broker ledger is required")
        self.ledger = ledger
        self.backend = backend

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        # The coordinator may hold its host mutex during forwarding; a broker
        # must not acquire that nonreentrant mutex again. SQLite's transaction
        # independently serializes the one-use claim.
        with closing(sqlite3.connect(self.ledger, timeout=2, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS placement_broker_request (
                token_sha256 TEXT NOT NULL, kind TEXT NOT NULL, owner TEXT NOT NULL,
                port INTEGER NOT NULL, wire_binding TEXT NOT NULL, state TEXT NOT NULL,
                observed_at REAL NOT NULL, PRIMARY KEY(token_sha256,kind))""")
            yield db

    def current_pin(self, runner: LocalOllamaRunner) -> OwnerPin | None:
        return self.backend.current_pin(runner)

    def _pin(self, runner: LocalOllamaRunner, owner: str) -> OwnerPin:
        pin = self.current_pin(runner)
        if pin is None or pin.runner != runner or pin.identity != owner:
            raise ProbeDeferred("placement_broker_owner_unverified")
        return pin

    def _private(self, runner: LocalOllamaRunner, owner: str) -> OwnerPin:
        pin = self._pin(runner, owner)
        if self.backend.exclusive(pin) is not True:
            raise ProbeDeferred("placement_broker_backend_isolation_unproven")
        return pin

    def request(
        self,
        runner: LocalOllamaRunner,
        owner: str,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None,
        deadline: float,
        maximum: int,
    ) -> dict[str, Any]:
        # Raw POST is never part of the broker interface, even for an isolated backend.
        if (
            method != "GET"
            or path not in ("/api/tags", "/api/ps", "/api/version")
            or data is not None
        ):
            raise ProbeDeferred("placement_broker_control_token_required")
        pin = self._pin(runner, owner)
        return self.backend.exchange(
            pin, method, path, b"", deadline=deadline, maximum=maximum, cancelled=lambda: False
        )

    @staticmethod
    def _binding(token: str, payload: bytes) -> str:
        try:
            if len(token) != 64:
                raise ValueError
            return hmac.digest(bytes.fromhex(token), payload, "sha256").hex()
        except ValueError:
            raise ProbeDeferred("placement_broker_token_invalid") from None

    def _claim(
        self,
        spec: PlacementSpec,
        owner: str,
        token: str,
        kind: str,
        payload: bytes,
        *,
        binding: str | None = None,
    ) -> BrokerClaim:
        wire = self._binding(token, payload)
        claim = BrokerClaim(
            sha256(token.encode("ascii")).hexdigest(), kind, owner, spec.runner.port, wire
        )
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT * FROM placement WHERE port=?", (spec.runner.port,)
                ).fetchone()
                if (
                    row is None
                    or row["owner"] != owner
                    or row["identity"] != spec.identity
                    or row["scope"] != spec.scope
                    or row["token"] != token
                    or row["device"] != spec.runner.device
                ):
                    raise ProbeDeferred("placement_broker_lease_mismatch")
                if kind == "generation":
                    receipt = db.execute(
                        "SELECT * FROM placement_dispatch WHERE token_sha256=?",
                        (claim.token_sha256,),
                    ).fetchone()
                    if (
                        row["state"] != "dispatching"
                        or receipt is None
                        or receipt["state"] != "dispatching"
                        or receipt["binding"] != binding
                        or receipt["wire_binding"] != wire
                        or receipt["owner"] != owner
                        or receipt["scope"] != spec.scope
                        or receipt["role"] != spec.role
                        or receipt["level"] != spec.level
                    ):
                        raise ProbeDeferred("placement_broker_dispatch_binding_mismatch")
                else:
                    intent = db.execute(
                        "SELECT * FROM placement_control_intent WHERE token_sha256=?",
                        (claim.token_sha256,),
                    ).fetchone()
                    if (
                        kind not in ("load", "unload")
                        or row["state"] != "uncertain"
                        or intent is None
                        or intent["kind"] != kind
                        or intent["identity"] != spec.identity
                        or intent["scope"] != spec.scope
                        or intent["owner"] != owner
                        or intent["port"] != claim.port
                        or intent["wire_binding"] != wire
                    ):
                        raise ProbeDeferred("placement_broker_control_intent_mismatch")
                # No overlapping broker request on the same backend, including
                # a forwarding receipt left by a crashed client/manager.
                pending = db.execute(
                    "SELECT 1 FROM placement_broker_request WHERE port=? AND owner=? AND state IN ('forwarding','uncertain') LIMIT 1",
                    (claim.port, owner),
                ).fetchone()
                if pending:
                    raise ProbeDeferred("placement_broker_request_busy_or_uncertain")
                prior = db.execute(
                    "SELECT 1 FROM placement_broker_request WHERE token_sha256=? AND kind=?",
                    (claim.token_sha256, kind),
                ).fetchone()
                if prior:
                    raise ProbeDeferred("placement_broker_token_consumed")
                db.execute(
                    "INSERT INTO placement_broker_request VALUES (?,?,?,?,?,?,?)",
                    (claim.token_sha256, kind, owner, claim.port, wire, "forwarding", time.time()),
                )
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return claim

    def _finish(self, claim: BrokerClaim, *, returned: bool) -> None:
        with self._db() as db:
            result = db.execute(
                "UPDATE placement_broker_request SET state=?, observed_at=? WHERE token_sha256=? AND kind=? AND owner=? AND wire_binding=? AND state='forwarding'",
                (
                    "returned" if returned else "uncertain",
                    time.time(),
                    claim.token_sha256,
                    claim.kind,
                    claim.owner,
                    claim.wire_binding,
                ),
            )
            if result.rowcount != 1:
                raise ProbeDeferred("placement_broker_claim_lost")

    def _forward(
        self,
        pin: OwnerPin,
        claim: BrokerClaim,
        payload: bytes,
        *,
        deadline: float,
        maximum: int,
        cancelled: Callable[[], bool],
        on_attempt: Callable[[], None],
    ) -> dict[str, Any]:
        try:
            if self._private(pin.runner, pin.identity) != pin or cancelled():
                raise ProbeDeferred("placement_broker_backend_changed")
            on_attempt()
            value = self.backend.exchange(
                pin,
                "POST",
                "/api/chat",
                payload,
                deadline=deadline,
                maximum=maximum,
                cancelled=cancelled,
            )
            if self._private(pin.runner, pin.identity) != pin:
                raise ProbeDeferred("placement_broker_backend_changed")
        except BaseException:
            self._finish(claim, returned=False)
            raise
        self._finish(claim, returned=True)
        return value

    def control_request(
        self, spec: PlacementSpec, owner: str, token: str, data: dict[str, Any], *, deadline: float
    ) -> dict[str, Any]:
        pin = self._private(spec.runner, owner)
        payload = _body(pin, "POST", "/api/chat", data)
        kind = "unload" if data.get("keep_alive") == 0 else "load"
        claim = self._claim(spec, owner, token, kind, payload)
        return self._forward(
            pin,
            claim,
            payload,
            deadline=deadline,
            maximum=8192,
            cancelled=lambda: False,
            on_attempt=lambda: None,
        )

    @staticmethod
    def _generation_body(spec: PlacementSpec, payload: bytes) -> None:
        """Independent broker check of model and exact placement/sampling options."""
        if len(payload) > 16 * 1024 * 1024:
            raise ProbeDeferred("placement_broker_generation_body_invalid")
        value = parse_json(payload)
        options = value.get("options")
        messages = value.get("messages")
        expected: dict[str, int | float] = dict(_profile_options(spec.runner, spec.profile))
        expected.update({"temperature": 0.0, "seed": spec.profile.seed})
        if (
            set(value) - {"model", "messages", "stream", "think", "keep_alive", "options", "format"}
            or value.get("model") != spec.model
            or value.get("stream") is not False
            or value.get("keep_alive") != "60s"
            or type(value.get("think")) is not type(spec.profile.think)
            or value.get("think") != spec.profile.think
            or type(options) is not dict
            or set(options) != set(expected) | {"num_predict"}
            or any(
                options.get(key) != val or type(options.get(key)) is not type(val)
                for key, val in expected.items()
            )
            or type(options.get("num_predict")) is not int
            or not 1 <= options["num_predict"] < spec.profile.context_tokens
            or type(messages) is not list
            or len(messages) not in (1, 2)
            or any(
                type(row) is not dict
                or set(row) != {"role", "content"}
                or not isinstance(row["content"], str)
                for row in messages
            )
            or [row["role"] for row in messages]
            != (["system", "user"] if len(messages) == 2 else ["user"])
        ):
            raise ProbeDeferred("placement_broker_generation_body_invalid")

    def generation_exchange(
        self,
        spec: PlacementSpec,
        lease: PlacementLease,
        binding: str,
        payload: bytes,
        *,
        deadline: float,
        maximum: int,
        before_send: Callable[[], None],
        on_attempt: Callable[[], None],
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        pin = self._private(spec.runner, lease.owner)
        if (
            lease.runner != spec.runner
            or lease.identity != spec.identity
            or lease.scope != spec.scope
        ):
            raise ProbeDeferred("placement_broker_lease_mismatch")
        self._generation_body(spec, payload)
        before_send()  # Actual coordinator consumes request, including wire binding.
        claim = self._claim(spec, lease.owner, lease.token, "generation", payload, binding=binding)
        return self._forward(
            pin,
            claim,
            payload,
            deadline=deadline,
            maximum=maximum,
            cancelled=cancelled,
            on_attempt=on_attempt,
        )

    def _exchange(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ProbeDeferred("placement_broker_dispatch_receipt_required")

    def status(self, runner: LocalOllamaRunner) -> dict[str, Any]:
        pin = self.current_pin(runner)
        if pin is None:
            return {
                "backend": self.backend.kind,
                "owner_verified": False,
                "exclusive_custody": False,
                "front_idle_verified": False,
                "idle_verified": False,
                "active": None,
                "uncertain": None,
            }
        exclusive = self.backend.exclusive(pin) is True
        active: set[str] = set()
        uncertain: set[str] = set()
        placement_state = None
        # Status is genuinely read-only: never create a ledger or broker table.
        if self.ledger.is_file():
            with closing(
                sqlite3.connect(self.ledger.as_uri() + "?mode=ro", uri=True, timeout=2)
            ) as db:
                tables = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if "placement_broker_request" in tables:
                    for token, state in db.execute(
                        "SELECT token_sha256,state FROM placement_broker_request WHERE port=? AND owner=?",
                        (runner.port, pin.identity),
                    ):
                        if state == "forwarding":
                            active.add(token)
                        elif state == "uncertain":
                            uncertain.add(token)
                if "placement_dispatch" in tables:
                    for token, state in db.execute(
                        "SELECT token_sha256,state FROM placement_dispatch WHERE port=? AND owner=?",
                        (runner.port, pin.identity),
                    ):
                        if state == "dispatching":
                            active.add(token)
                        elif state == "uncertain":
                            uncertain.add(token)
                if "placement" in tables:
                    row = db.execute(
                        "SELECT state,owner FROM placement WHERE port=?", (runner.port,)
                    ).fetchone()
                    if row is not None:
                        placement_state = row[0] if row[1] == pin.identity else "foreign_owner"
        front_idle = exclusive and not active and not uncertain
        return {
            "backend": self.backend.kind,
            "owner_verified": True,
            "exclusive_custody": exclusive,
            "front_idle_verified": front_idle,
            "idle_verified": front_idle and placement_state in (None, "idle"),
            "placement_state": placement_state,
            "active": len(active),
            "uncertain": len(uncertain),
        }

    def runner_idle(self, runner: LocalOllamaRunner, owner: str) -> bool:
        # A coordinator's own unsent control intent is allowed at this boundary;
        # the coordinator checks exact idle row ownership before recording that intent.
        return (
            self._pin(runner, owner) == self.current_pin(runner)
            and self.status(runner)["front_idle_verified"] is True
        )
