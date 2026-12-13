"""Timing-aware speculative loads on an exclusively owned benchmark server."""

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic_ns

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.model_demand import DemandHistory
from potbot.evaluation.model_residency import Admission, Footprint, Snapshot


def _now_ms() -> int:
    return monotonic_ns() // 1_000_000


@dataclass(frozen=True, slots=True)
class NetWait:
    """Opt into expected next-request savings instead of the fit percentage.

    interruption_ms is additional measured or simulated contention on a
    wrong, unfinished load. A serial load always runs to completion.
    """

    interruption_ms: int = 0
    minimum_saving_ms: int = 0

    def __post_init__(self) -> None:
        if any(type(x) is not int or x < 0 for x in (self.interruption_ms, self.minimum_saving_ms)):
            raise InvalidInputError("Waiting costs must be nonnegative integer milliseconds")


@dataclass(frozen=True, slots=True)
class WaitEstimate:
    probability: float
    saved_ms: float
    blocked_ms: float
    net_ms: float


@dataclass(frozen=True, slots=True)
class Timing:
    reason: str
    elapsed_ms: int
    required_ms: int
    comparable: int
    sufficient: int
    estimate: WaitEstimate | None = None


class _Deferred(Exception):
    pass


class IdleDemandHistory(DemandHistory):
    """Learn gaps between an empty queue and the next request arrival.

    The serial owner calls idle() when work drains and arrival() at the first
    new request, using the original arrival timestamp if dispatch was delayed.
    Preload is synchronous. The owner must exclude concurrent model changes.
    """

    def __init__(
        self,
        profiles: Mapping[str, Footprint],
        *,
        pending: Callable[[], bool],
        clock_ms: Callable[[], int] = _now_ms,
        window: int = 64,
        min_transitions: int = 2,
        minimum_percent: int = 80,
        min_gaps: int = 5,
        fit_percent: int = 90,
        margin_percent: int = 20,
        net_wait: NetWait | None = None,
    ):
        super().__init__(
            profiles,
            window=window,
            min_transitions=min_transitions,
            minimum_percent=minimum_percent,
        )
        if (
            not callable(pending)
            or not callable(clock_ms)
            or type(min_gaps) is not int
            or not 1 <= min_gaps <= window
            or type(fit_percent) is not int
            or not 1 <= fit_percent <= 100
            or type(margin_percent) is not int
            or not 0 <= margin_percent <= 1000
        ):
            raise InvalidInputError("Invalid idle forecast configuration")
        if net_wait is not None and not isinstance(net_wait, NetWait):
            raise InvalidInputError("Invalid wait policy")
        self._net = net_wait
        self._clock = clock_ms
        self._pending = pending
        self._min_gaps = min_gaps
        self._fit = fit_percent
        self._margin = margin_percent
        self._gaps: deque[int] = deque(maxlen=window)
        self._start: int | None = None
        self._last_arrival = -1
        self._attempted = False
        self._loads: dict[str, deque[int]] = {k: deque(maxlen=window) for k in profiles}

    def _now(self) -> int:
        t = self._clock()
        if (
            type(t) is not int
            or t < 0
            or t < self._last_arrival
            or self._start is not None
            and t < self._start
        ):
            raise StateMismatchError("Invalid monotonic timestamp")
        return t

    def idle(self) -> None:
        if self._start is None:
            self._start = self._now()
            self._attempted = False

    def arrival(self, at_ms: int | None = None) -> None:
        now = self._now()
        at = now if at_ms is None else at_ms
        if (
            type(at) is not int
            or at < 0
            or at > now
            or at < self._last_arrival
            or self._start is not None
            and at < self._start
        ):
            raise InvalidInputError("Invalid request arrival timestamp")
        if self._start is not None:
            self._gaps.append(at - self._start)
            self._start = None
        self._last_arrival = at

    def timing(self) -> Timing:
        forecast = self.forecast()
        worker = forecast.next_worker
        if self._start is None or worker is None:
            return Timing("not_idle" if self._start is None else "withheld", 0, 0, 0, 0)
        elapsed = self._now() - self._start
        duration = max(self._profiles[worker].reload_ms, max(self._loads[worker], default=0))
        required = (duration * (100 + self._margin) + 99) // 100
        comparable = sum(g > elapsed for g in self._gaps)
        sufficient = sum(g >= elapsed + required for g in self._gaps)
        estimate = None
        reason = "ready"
        if self._attempted:
            reason = "already_attempted"
        elif not duration:
            reason = "unknown_duration"
        elif comparable < self._min_gaps:
            reason = "insufficient_history"
        elif self._net is not None:
            # Use one prior count per worker, so a handful of matches cannot
            # imply perfect prediction. Assume gaps and worker choice are
            # independent. Cap progress at the nominal load duration and
            # charge the safety margin only on the downside.
            remaining = [gap - elapsed for gap in self._gaps if gap > elapsed]
            hits = forecast.matches + 1
            total = forecast.transitions + len(self._profiles)
            scale = total * comparable
            saved = hits * sum(min(duration, gap) for gap in remaining)
            blocked = (total - hits) * sum(
                required - gap + self._net.interruption_ms for gap in remaining if gap < required
            )
            estimate = WaitEstimate(
                hits / total, saved / scale, blocked / scale, (saved - blocked) / scale
            )
            # Compare integers before rounding any values for reporting.
            if saved - blocked <= self._net.minimum_saving_ms * scale:
                reason = "insufficient_saving"
        elif 100 * sufficient < self._fit * comparable:
            reason = "short_window"
        return Timing(reason, elapsed, required, comparable, sufficient, estimate)

    def preload(
        self,
        allowed: frozenset[str],
        *,
        reserve_bytes: int,
        budget_bytes: int,
        inspect: Callable[[], Snapshot],
        load: Callable[[str], None],
        unload: Callable[[str], None],
    ) -> Admission:
        """Check time and queue again after memory checks, before dispatch."""

        def guard() -> str:
            if self._pending() is not False:
                return "pending"
            return self.timing().reason

        def guarded_load(name: str) -> None:
            reason = guard()
            if reason != "ready":
                raise _Deferred(reason)
            self._attempted = True
            start = self._now()
            load(name)
            elapsed = self._now() - start
            if elapsed < 0:
                raise StateMismatchError("Load clock regressed")
            self._loads[name].append(elapsed)

        reason = guard()
        if reason == "ready":
            try:
                return super().preload(
                    allowed,
                    reserve_bytes=reserve_bytes,
                    budget_bytes=budget_bytes,
                    inspect=inspect,
                    load=guarded_load,
                    unload=unload,
                )
            except _Deferred as exc:
                reason = str(exc)
        return Admission(False, reason, (), 0, inspect().available_bytes)
