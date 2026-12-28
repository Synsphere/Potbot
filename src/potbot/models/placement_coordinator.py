"""Durable, cooperative host model placement and inference leases.

The transport must be bound to an authenticated, managed listener. This module
never starts a runner, adopts unknown residency, or releases an uncertain lease.
It is not enabled in normal routing until the ownership/qualification and
resource observers and all participating generation/benchmark paths are wired.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import ModelRequirement
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.gpu_placement_reservation import reserve_gpu_placement
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.providers.contracts import model_name
from potbot.models.providers.ollama_cpu import _profile_options

_SHA = re.compile(r"[a-f0-9]{64}")
ProgressObserver = Callable[[str, str, str, str, str, int | None], object]


@dataclass(frozen=True, slots=True)
class PlacementSpec:
    runner: LocalOllamaRunner
    model: str
    manifest: str
    profile: LocalGenerationProfile
    role: str
    level: str
    ram_floor_mib: int
    vram_floor_mib: int

    def __post_init__(self) -> None:
        requirement = ModelRequirement(self.role, self.level)
        if (
            model_name(self.model) != self.model
            or not re.fullmatch(
                r"[A-Za-z0-9_-][A-Za-z0-9_.-]*:[A-Za-z0-9_-][A-Za-z0-9_.-]*", self.model
            )
            or re.search(r"[:/-]cloud(?:$|[-:])", self.model.lower())
            or not _SHA.fullmatch(self.manifest)
            or requirement.specialization is None
            or requirement.difficulty == "auto"
            or type(self.ram_floor_mib) is not int
            or self.ram_floor_mib < 1024
            or type(self.vram_floor_mib) is not int
            or (
                self.runner.device == "cpu"
                and (
                    self.vram_floor_mib != 0
                    or self.profile.gpu_layers is not None
                    or self.profile.minimum_vram_fraction is not None
                )
            )
            or (
                self.runner.device == "gpu"
                and (
                    self.vram_floor_mib < 1024
                    or self.profile.gpu_layers is None
                    or self.profile.minimum_vram_fraction is None
                )
            )
        ):
            raise InvalidInputError("Invalid exact local placement specification")
        object.__setattr__(self, "level", requirement.difficulty)

    @property
    def identity(self) -> str:
        # Role and difficulty are authorized separately on every lease. They
        # do not change the model's resident generation configuration.
        return content_hash(
            [self.runner.to_dict(), self.model, self.manifest, self.profile.to_dict()]
        )

    @property
    def scope(self) -> str:
        return content_hash(
            [self.identity, self.role, self.level, self.ram_floor_mib, self.vram_floor_mib]
        )


@dataclass(frozen=True, slots=True)
class PhysicalObservation:
    observed: float
    available_ram_mib: int | None
    free_vram_mib: int | None
    all_allocations_accounted: bool
    competing_gpu_load_absent: bool


@dataclass(frozen=True, slots=True)
class PlacementLease:
    runner: LocalOllamaRunner
    identity: str
    owner: str
    scope: str
    token: str = field(repr=False)
    preloaded: bool = False


class Authority(Protocol):
    def permitted(self, spec: PlacementSpec) -> bool:
        """Recheck exact role/level, receipt, binary/store/profile and floor pins."""
        ...

    def owner(self, runner: LocalOllamaRunner) -> str | None:
        """Independent authenticated managed listener incarnation; not a PID alone."""
        ...

    def physical(self, spec: PlacementSpec, *, cold: bool) -> PhysicalObservation:
        """Sample RAM/VRAM and all relevant runner/competing allocation state."""
        ...

    def runner_idle(self, runner: LocalOllamaRunner, owner: str) -> bool:
        """Prove no active, queued or uncertain work at this managed listener."""
        ...

    def owner_gone(self, runner: LocalOllamaRunner, previous_owner: str) -> bool:
        """Prove the old listener AND its loader/inference children have ended."""
        ...


class OwnerTransport(Protocol):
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
        """Bounded, authenticated request to the named owner; no raw occupied-port trust."""
        ...


class PlacementCoordinator:
    """Host-scoped durable ledger. One ledger path must be shared by all workers."""

    def __init__(
        self,
        ledger: Path,
        authority: Authority,
        transport: OwnerTransport,
        *,
        progress: ProgressObserver | None = None,
        require_broker: bool = False,
    ):
        if (
            not ledger.is_absolute()
            or ledger.is_symlink()
            or not ledger.parent.is_dir()
            or ledger.resolve() != ledger
        ):
            raise InvalidInputError("A private operator placement ledger is required")
        self.ledger = ledger
        self.authority = authority
        self.transport = transport
        self.progress = progress
        self.require_broker = require_broker
        if require_broker and not callable(getattr(transport, "control_request", None)):
            raise InvalidInputError("Managed placement requires a gated broker transport")

    def _notice(self, operation_id: str, spec: PlacementSpec, operation: str, state: str) -> None:
        """Best-effort metadata only; Ollama has no granular placement percentage."""
        if self.progress is not None:
            try:
                self.progress(operation_id, spec.model, spec.runner.device, operation, state, None)
            except Exception:
                pass  # Notification failure must not settle or invalidate a lease.

    @contextmanager
    def _locked(self) -> Iterator[sqlite3.Connection]:
        with reserve_gpu_placement():
            with closing(sqlite3.connect(self.ledger, timeout=0, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA synchronous=FULL")
                db.execute("""CREATE TABLE IF NOT EXISTS placement (
                    port INTEGER PRIMARY KEY, device TEXT NOT NULL, identity TEXT NOT NULL,
                    owner TEXT NOT NULL, state TEXT NOT NULL, scope TEXT NOT NULL, token TEXT NOT NULL,
                    idle_since REAL NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS placement_backoff (
                    port INTEGER PRIMARY KEY, failures INTEGER NOT NULL, retry_after REAL NOT NULL)""")
                db.execute("""CREATE TABLE IF NOT EXISTS placement_dispatch (
                    token_sha256 TEXT PRIMARY KEY, binding TEXT NOT NULL, identity TEXT NOT NULL,
                    scope TEXT NOT NULL, owner TEXT NOT NULL, port INTEGER NOT NULL,
                    role TEXT NOT NULL, level TEXT NOT NULL, state TEXT NOT NULL, observed_at REAL NOT NULL, wire_binding TEXT NOT NULL DEFAULT '')""")
                fields = {row[1] for row in db.execute("PRAGMA table_info(placement_dispatch)")}
                if "wire_binding" not in fields:
                    db.execute(
                        "ALTER TABLE placement_dispatch ADD COLUMN wire_binding TEXT NOT NULL DEFAULT ''"
                    )
                db.execute("""CREATE TABLE IF NOT EXISTS placement_control_intent (
                    token_sha256 TEXT PRIMARY KEY, kind TEXT NOT NULL, identity TEXT NOT NULL,
                    scope TEXT NOT NULL, owner TEXT NOT NULL, port INTEGER NOT NULL,
                    wire_binding TEXT NOT NULL, observed_at REAL NOT NULL)""")
                yield db

    def _owner(self, spec: PlacementSpec, expected: str | None = None) -> str:
        owner = self.authority.owner(spec.runner)
        if (
            not isinstance(owner, str)
            or not _SHA.fullmatch(owner)
            or (expected is not None and expected != owner)
        ):
            raise ProbeDeferred("placement_owner_unverified")
        return owner

    def _request(
        self,
        spec: PlacementSpec,
        owner: str,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        *,
        timeout: int = 10,
        control_token: str | None = None,
        control_db: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        self._owner(spec, owner)
        broker_control = getattr(self.transport, "control_request", None)
        if method == "POST" and self.require_broker and broker_control is not None:
            if not control_token or data is None or control_db is None:
                raise ProbeDeferred("placement_broker_control_token_required")
            payload = json.dumps(data, separators=(",", ":")).encode("ascii")
            kind = "unload" if data.get("keep_alive") == 0 else "load"
            control_db.execute(
                "INSERT INTO placement_control_intent VALUES (?,?,?,?,?,?,?,?)",
                (
                    sha256(control_token.encode("ascii")).hexdigest(),
                    kind,
                    spec.identity,
                    spec.scope,
                    owner,
                    spec.runner.port,
                    hmac.digest(bytes.fromhex(control_token), payload, "sha256").hex(),
                    time.time(),
                ),
            )
            result = broker_control(
                spec, owner, control_token, data, deadline=time.monotonic() + timeout
            )
        else:
            if method == "POST" and self.require_broker:
                raise ProbeDeferred("placement_broker_required")
            result = self.transport.request(
                spec.runner,
                owner,
                method,
                path,
                data=data,
                deadline=time.monotonic() + timeout,
                maximum=256 * 1024 if method == "GET" else 8192,
            )
        self._owner(spec, owner)
        if not isinstance(result, dict):
            raise ProbeDeferred("placement_response_invalid")
        return result

    def _inventory(
        self, spec: PlacementSpec, owner: str, *, resident: bool
    ) -> list[dict[str, Any]]:
        models = self._request(spec, owner, "GET", "/api/ps" if resident else "/api/tags").get(
            "models"
        )
        if (
            not isinstance(models, list)
            or len(models) > 128
            or any(not isinstance(row, dict) for row in models)
        ):
            raise ProbeDeferred("placement_inventory_invalid")
        return models

    @staticmethod
    def _match(spec: PlacementSpec, row: dict[str, Any]) -> bool:
        return (
            row.get("name") == spec.model
            and row.get("digest") in (spec.manifest, "sha256:" + spec.manifest)
            and not row.get("remote_host")
            and not row.get("remote_model")
        )

    def _tag(self, spec: PlacementSpec, owner: str) -> None:
        rows = [
            row
            for row in self._inventory(spec, owner, resident=False)
            if row.get("name") == spec.model
        ]
        if len(rows) != 1 or not self._match(spec, rows[0]):
            raise ProbeDeferred("placement_manifest_mismatch")

    def _resident(self, spec: PlacementSpec, owner: str) -> bool:
        rows = self._inventory(spec, owner, resident=True)
        if not rows:
            return False
        if len(rows) != 1 or not self._match(spec, rows[0]):
            raise ProbeDeferred("placement_external_or_mismatched_residency")
        size, vram = rows[0].get("size"), rows[0].get("size_vram")
        fraction = spec.profile.minimum_vram_fraction
        if (
            type(size) is not int
            or type(vram) is not int
            or size <= 0
            or not 0 <= vram <= size
            or (spec.runner.device == "cpu" and vram != 0)
            or (spec.runner.device == "gpu" and (fraction is None or vram < fraction * size))
        ):
            raise ProbeDeferred("placement_device_mismatch")
        return True

    def _guard(self, spec: PlacementSpec, *, cold: bool) -> None:
        if self.authority.permitted(spec) is not True:
            raise ProbeDeferred("placement_qualification_or_policy_held")
        snapshot = self.authority.physical(spec, cold=cold)
        if (
            not 0 <= time.monotonic() - snapshot.observed <= 2
            or snapshot.all_allocations_accounted is not True
            or type(snapshot.available_ram_mib) is not int
            or snapshot.available_ram_mib < (spec.ram_floor_mib if cold else 1024)
        ):
            raise ProbeDeferred("placement_ram_or_occupancy_held")
        if spec.runner.device == "gpu" and (
            snapshot.competing_gpu_load_absent is not True
            or type(snapshot.free_vram_mib) is not int
            or snapshot.free_vram_mib < (spec.vram_floor_mib if cold else 0)
        ):
            raise ProbeDeferred("placement_vram_or_occupancy_held")

    @staticmethod
    def _row(db: sqlite3.Connection, port: int) -> sqlite3.Row | None:
        row = db.execute("SELECT * FROM placement WHERE port=?", (port,)).fetchone()
        if row is None or isinstance(row, sqlite3.Row):
            return row
        raise InvalidInputError("Invalid placement ledger row")

    @staticmethod
    def _write(
        db: sqlite3.Connection, spec: PlacementSpec, owner: str, state: str, token: str
    ) -> None:
        # Autocommitted, synchronous journal BEFORE any potentially mutating request.
        db.execute(
            "INSERT OR REPLACE INTO placement VALUES (?,?,?,?,?,?,?,?)",
            (
                spec.runner.port,
                spec.runner.device,
                spec.identity,
                owner,
                state,
                spec.scope,
                token,
                time.time(),
            ),
        )

    @staticmethod
    def _exact(row: sqlite3.Row, spec: PlacementSpec, owner: str) -> bool:
        return bool(
            row["identity"] == spec.identity
            and row["owner"] == owner
            and row["device"] == spec.runner.device
        )

    @staticmethod
    def _backoff(db: sqlite3.Connection, port: int) -> None:
        old = db.execute("SELECT failures FROM placement_backoff WHERE port=?", (port,)).fetchone()
        failures = min(7, (old[0] if old else 0) + 1)
        db.execute(
            "INSERT OR REPLACE INTO placement_backoff VALUES (?,?,?)",
            (port, failures, time.time() + min(60, 2 ** (failures - 1))),
        )

    @staticmethod
    def _settled(response: dict[str, Any], spec: PlacementSpec, reason: str) -> bool:
        message = response.get("message", {})
        return (
            response.get("model") == spec.model
            and response.get("done") is True
            and response.get("done_reason") == reason
            and response.get("eval_count", 0) == 0
            and response.get("prompt_eval_count", 0) == 0
            and isinstance(message, dict)
            and message.get("content", "") == ""
            and message.get("thinking", "") in (None, "")
        )

    def acquire(
        self, spec: PlacementSpec, *, before_load: Callable[[], None] | None = None
    ) -> PlacementLease:
        """Load exactly one cold model or reuse its own idle allocation; lease inference."""
        with self._locked() as db:
            port = spec.runner.port
            backoff = db.execute(
                "SELECT retry_after FROM placement_backoff WHERE port=?", (port,)
            ).fetchone()
            if backoff and backoff[0] > time.time():
                raise ProbeDeferred("placement_backoff")
            operation_id = None
            try:
                if self.authority.permitted(spec) is not True:
                    raise ProbeDeferred("placement_qualification_or_policy_held")
                owner = self._owner(spec)
                row = self._row(db, port)
                if row is not None and (
                    not self._exact(row, spec, owner) or row["state"] != "idle"
                ):
                    raise ProbeDeferred("placement_existing_lease_or_uncertain")
                # No placement can assume an uncertain peer released RAM. GPU
                # models are exclusive across runners; CPU and GPU may execute
                # concurrently after their separately measured reservations.
                peer = db.execute(
                    """SELECT 1 FROM placement WHERE port<>? AND
                    (state='uncertain' OR (device='gpu' AND ?='gpu')) LIMIT 1""",
                    (port, spec.runner.device),
                ).fetchone()
                if peer:
                    raise ProbeDeferred("placement_peer_busy_or_uncertain")
                self._tag(spec, owner)
                resident = self._resident(spec, owner)
                if resident and row is None:
                    raise ProbeDeferred("placement_external_residency")
                if self.authority.runner_idle(spec.runner, owner) is not True:
                    raise ProbeDeferred("placement_runner_not_idle")
                self._guard(spec, cold=not resident)
                token = secrets.token_hex(32)
                if not resident:
                    if before_load is not None:
                        before_load()
                    self._write(db, spec, owner, "uncertain", token)
                    operation_id = secrets.token_hex(16)
                    self._notice(operation_id, spec, "load", "started")
                    self._guard(spec, cold=True)
                    response = self._request(
                        spec,
                        owner,
                        "POST",
                        "/api/chat",
                        {
                            "model": spec.model,
                            "messages": [],
                            "stream": False,
                            "keep_alive": "60s",
                            "options": _profile_options(spec.runner, spec.profile),
                        },
                        timeout=spec.profile.qualification_timeout_seconds,
                        control_token=token,
                        control_db=db,
                    )
                    if not self._settled(response, spec, "load"):
                        raise ProbeDeferred("placement_load_uncertain")
                    self._tag(spec, owner)
                    if not self._resident(spec, owner):
                        raise ProbeDeferred("placement_load_unverified")
                    self._guard(spec, cold=False)
                self._write(db, spec, owner, "active", token)
                db.execute("DELETE FROM placement_backoff WHERE port=?", (port,))
                if operation_id is not None:
                    self._notice(operation_id, spec, "load", "completed")
                return PlacementLease(
                    spec.runner, spec.identity, owner, spec.scope, token, resident
                )
            except Exception:
                if operation_id is not None:
                    self._notice(operation_id, spec, "load", "uncertain")
                self._backoff(db, port)
                raise

    def validate_dispatch(self, spec: PlacementSpec, lease: PlacementLease) -> None:
        """Exact active lease and freshly verified placement; original provider guards still apply."""
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            if (
                row is None
                or not self._exact(row, spec, lease.owner)
                or row["state"] != "active"
                or lease.runner != spec.runner
                or lease.identity != spec.identity
                or lease.scope != spec.scope
                or row["scope"] != spec.scope
                or row["token"] != lease.token
            ):
                raise ProbeDeferred("placement_lease_mismatch")
            self._owner(spec, lease.owner)
            self._tag(spec, lease.owner)
            if not self._resident(spec, lease.owner):
                raise ProbeDeferred("placement_not_resident")
            self._guard(spec, cold=False)

    @staticmethod
    def _dispatch_token(lease: PlacementLease) -> str:
        return sha256(lease.token.encode("ascii")).hexdigest()

    def begin_dispatch(
        self, spec: PlacementSpec, lease: PlacementLease, binding: str, *, wire_binding: str = ""
    ) -> None:
        """Consume the exact active lease once; commit request binding before bytes."""
        if (
            not isinstance(binding, str)
            or not _SHA.fullmatch(binding)
            or (wire_binding and not _SHA.fullmatch(wire_binding))
        ):
            raise InvalidInputError("Invalid placement dispatch binding")
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            if (
                row is None
                or not self._exact(row, spec, lease.owner)
                or row["state"] != "active"
                or lease.runner != spec.runner
                or lease.identity != spec.identity
                or lease.scope != spec.scope
                or row["scope"] != spec.scope
                or row["token"] != lease.token
            ):
                raise ProbeDeferred("placement_lease_mismatch")
            self._owner(spec, lease.owner)
            self._tag(spec, lease.owner)
            if not self._resident(spec, lease.owner):
                raise ProbeDeferred("placement_not_resident")
            self._guard(spec, cold=False)
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "INSERT INTO placement_dispatch VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        self._dispatch_token(lease),
                        binding,
                        lease.identity,
                        lease.scope,
                        lease.owner,
                        lease.runner.port,
                        spec.role,
                        spec.level,
                        "dispatching",
                        time.time(),
                        wire_binding,
                    ),
                )
                self._write(db, spec, lease.owner, "dispatching", lease.token)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def settle_dispatch(
        self, spec: PlacementSpec, lease: PlacementLease, binding: str, status: str
    ) -> None:
        """Only the request-bound receipt can settle; an unknown send remains fenced."""
        if status not in ("terminal", "unsent", "uncertain"):
            raise InvalidInputError("Invalid placement dispatch settlement")
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            receipt = db.execute(
                "SELECT * FROM placement_dispatch WHERE token_sha256=?",
                (self._dispatch_token(lease),),
            ).fetchone()
            if (
                row is None
                or receipt is None
                or not self._exact(row, spec, lease.owner)
                or row["state"] != "dispatching"
                or row["token"] != lease.token
                or row["scope"] != spec.scope
                or lease.scope != spec.scope
                or lease.runner != spec.runner
                or receipt["binding"] != binding
                or receipt["state"] != "dispatching"
                or receipt["identity"] != spec.identity
                or receipt["owner"] != lease.owner
                or receipt["scope"] != spec.scope
                or receipt["port"] != spec.runner.port
                or receipt["role"] != spec.role
                or receipt["level"] != spec.level
            ):
                raise ProbeDeferred("placement_dispatch_receipt_mismatch")
            # Fence durably before any owner/inventory read. An ambiguous
            # settlement cannot implicitly permit another placement.
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "UPDATE placement_dispatch SET state='uncertain', observed_at=? WHERE token_sha256=?",
                    (time.time(), self._dispatch_token(lease)),
                )
                self._write(db, spec, lease.owner, "uncertain", lease.token)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            if status == "uncertain":
                return
            self._owner(spec, lease.owner)
            self._tag(spec, lease.owner)
            resident = self._resident(spec, lease.owner)
            if status == "terminal" and not resident:
                raise ProbeDeferred("placement_terminal_residency_unverified")
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "UPDATE placement_dispatch SET state=?, observed_at=? WHERE token_sha256=?",
                    (status, time.time(), self._dispatch_token(lease)),
                )
                if resident:
                    self._write(db, spec, lease.owner, "idle", "")
                else:
                    db.execute("DELETE FROM placement WHERE port=?", (spec.runner.port,))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def finish(self, spec: PlacementSpec, lease: PlacementLease, *, terminal: bool) -> None:
        """Only the exact token may settle. Unknown dispatch leaves a durable fence."""
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            if (
                row is None
                or not self._exact(row, spec, lease.owner)
                or row["state"] != "active"
                or lease.runner != spec.runner
                or lease.identity != spec.identity
                or lease.scope != spec.scope
                or row["scope"] != spec.scope
                or row["token"] != lease.token
            ):
                raise ProbeDeferred("placement_lease_mismatch")
            self._write(db, spec, lease.owner, "uncertain", lease.token)
            if terminal is True:
                self._owner(spec, lease.owner)
                if self._resident(spec, lease.owner):
                    self._write(db, spec, lease.owner, "idle", "")
                else:
                    db.execute("DELETE FROM placement WHERE port=?", (spec.runner.port,))

    def unload_idle(
        self,
        spec: PlacementSpec,
        *,
        minimum_idle_seconds: int = 60,
        switch_to: PlacementSpec | None = None,
    ) -> bool:
        """Unload only exact coordinator-owned idle weights, never an active lease."""
        if type(minimum_idle_seconds) is not int or minimum_idle_seconds < 60:
            raise InvalidInputError("Idle model release requires a bounded age")
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            if (
                row is None
                or row["state"] != "idle"
                or row["identity"] != spec.identity
                or (switch_to is None and time.time() - row["idle_since"] < minimum_idle_seconds)
            ):
                return False
            owner = self._owner(spec, row["owner"])
            if (
                self.authority.permitted(spec) is not True
                or self.authority.runner_idle(spec.runner, owner) is not True
            ):
                return False
            self._tag(spec, owner)
            if switch_to is not None:
                # Immediate demand-bound switch only of our exact, independently
                # proven idle allocation. No age-based evictions of other work.
                if (
                    switch_to.identity == spec.identity
                    or not (
                        switch_to.runner == spec.runner
                        or (switch_to.runner.device == "gpu" and spec.runner.device == "gpu")
                    )
                    or self.authority.permitted(switch_to) is not True
                ):
                    return False
                next_owner = self._owner(switch_to)
                if switch_to.runner != spec.runner and (
                    self._row(db, switch_to.runner.port) is not None
                    or self.authority.runner_idle(switch_to.runner, next_owner) is not True
                    or self._inventory(switch_to, next_owner, resident=True)
                ):
                    return False
                self._guard(spec, cold=False)
            if self._resident(spec, owner):
                control_token = secrets.token_hex(32)
                self._write(db, spec, owner, "uncertain", control_token)
                operation_id = secrets.token_hex(16)
                self._notice(operation_id, spec, "unload", "started")
                try:
                    if self.authority.runner_idle(spec.runner, owner) is not True:
                        raise ProbeDeferred("placement_runner_not_idle")
                    response = self._request(
                        spec,
                        owner,
                        "POST",
                        "/api/chat",
                        {
                            "model": spec.model,
                            "messages": [],
                            "stream": False,
                            "keep_alive": 0,
                        },
                        control_token=control_token,
                        control_db=db,
                    )
                    if not self._settled(response, spec, "unload") or self._resident(spec, owner):
                        raise ProbeDeferred("placement_unload_uncertain")
                    db.execute("DELETE FROM placement WHERE port=?", (spec.runner.port,))
                except Exception:
                    self._notice(operation_id, spec, "unload", "uncertain")
                    raise
                self._notice(operation_id, spec, "unload", "completed")
            else:
                db.execute("DELETE FROM placement WHERE port=?", (spec.runner.port,))
            return True

    def reconcile_replaced_owner(self, spec: PlacementSpec) -> bool:
        """No timeout-based reassignment; old process tree must be proven gone."""
        with self._locked() as db:
            row = self._row(db, spec.runner.port)
            if row is None or row["identity"] != spec.identity:
                return False
            owner = self._owner(spec)
            if (
                owner == row["owner"]
                or self.authority.owner_gone(spec.runner, row["owner"]) is not True
            ):
                return False
            if self.authority.runner_idle(spec.runner, owner) is not True or self._inventory(
                spec, owner, resident=True
            ):
                return False
            db.execute(
                "UPDATE placement_dispatch SET state='uncertain', observed_at=? WHERE port=? AND owner=? AND state='dispatching'",
                (time.time(), spec.runner.port, row["owner"]),
            )
            db.execute("DELETE FROM placement WHERE port=?", (spec.runner.port,))
            db.execute("DELETE FROM placement_backoff WHERE port=?", (spec.runner.port,))
            return True
