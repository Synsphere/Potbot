"""Opt-in serial worker measurements. Never forward job or provider payloads."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from potbot.domain.auth import WorkspaceContext


@dataclass(slots=True)
class _Sample:
    prior: datetime | None = None
    first_pin: str | None = None
    first_warm: bool | None = None
    first_load_ms: int | None = None
    warm: int = 0
    cold: int = 0
    load_ms: int = 0


_current: ContextVar[_Sample | None] = ContextVar("queue_sample", default=None)
_MS = timedelta(milliseconds=1)


def observe_cpu(pin: str | None, *, load_ms: int | None) -> None:
    """Called only after the existing CPU and manifest checks have succeeded."""
    sample = _current.get()
    if sample is None or pin is None:
        return
    if sample.first_pin is None:
        sample.first_pin = pin
        sample.first_warm = load_ms is None
        sample.first_load_ms = load_ms
    if load_ms is None:
        sample.warm += 1
    else:
        sample.cold += 1
        sample.load_ms += load_ms


class QueueTelemetry:
    """One stream per serial runner. Only relative durations and local slots escape.

    Set POTBOT_QUEUE_TELEMETRY=1 before starting the worker. The usual local
    event logger supplies its envelope timestamp. Slots are meaningful only
    within a continuous stream. A null gap starts a new sequence.
    """

    def __init__(self, logger: Any | None) -> None:
        self._logger = logger
        self._scope: WorkspaceContext | None = None
        self._slots: dict[str, int] = {}
        self._previous: datetime | None = None

    def reset(self) -> None:
        self._scope = None
        self._previous = None
        self._slots.clear()

    @contextmanager
    def job(self, context: WorkspaceContext, generation: int) -> Iterator[None]:
        # A retry's original creation time is not its requeue time.
        sample = _Sample() if self._logger is not None and generation == 1 else None
        if context != self._scope or sample is None:
            self.reset()
        self._scope = context if sample is not None else None
        token = _current.set(sample)
        if sample is not None:
            sample.prior = self._previous
        self._previous = None
        try:
            yield
        finally:
            _current.reset(token)
            if self._previous is None:
                self.reset()

    def finished(self, row: Mapping[str, Any]) -> None:
        """Only the owner of a committed finish may publish a sample."""
        sample = _current.get()
        if sample is None or self._logger is None:
            return
        try:
            created, started, finished = (
                datetime.fromisoformat(row[key])
                for key in ("created_at", "started_at", "finished_at")
            )
            if created.tzinfo is None or not created <= started <= finished:
                return
            prior = sample.prior
            if prior is not None and started < prior:
                return
            pin = sample.first_pin
            if pin is not None and pin not in self._slots and len(self._slots) >= 64:
                self._slots.clear()
                prior = None
            slot = self._slots.setdefault(pin, len(self._slots) + 1) if pin is not None else None
            self._logger.emit(
                "queue.sample",
                version=1,
                queue_ms=(started - created) // _MS,
                run_ms=(finished - started) // _MS,
                arrival_gap_ms=None if prior is None else max(0, (created - prior) // _MS),
                already_queued=None if prior is None else created <= prior,
                first_cpu_slot=slot,
                first_cpu_warm=sample.first_warm,
                first_load_ms=sample.first_load_ms,
                warm_checks=sample.warm,
                cold_checks=sample.cold,
                load_ms=sample.load_ms,
                succeeded=row["state"] == "succeeded",
            )
            if row["state"] == "succeeded":
                self._previous = finished
        except Exception:
            # An optional measurement cannot change the durable job outcome.
            self.reset()
