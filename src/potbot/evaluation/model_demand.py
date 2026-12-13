"""Forecast demand from a bounded sequence of admitted benchmark workers.

Use one instance per serial benchmark and pinned deployment panel. Store only
worker IDs. Forecasts affect RAM management, never correctness or routing.
"""

from collections import Counter, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from itertools import pairwise

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.model_residency import Admission, Footprint, Snapshot, ensure_resident


@dataclass(frozen=True, slots=True)
class Forecast:
    weights: dict[str, int]
    next_worker: str | None
    matches: int
    transitions: int


class DemandHistory:
    """Count recent demand and learn first-order transitions, with no lookahead."""

    def __init__(
        self,
        profiles: Mapping[str, Footprint],
        *,
        window: int = 64,
        min_transitions: int = 2,
        minimum_percent: int = 80,
    ):
        if (
            not profiles
            or type(window) is not int
            or not 3 <= window <= 10000
            or type(min_transitions) is not int
            or not 2 <= min_transitions < window
            or type(minimum_percent) is not int
            or not 51 <= minimum_percent <= 100
            or any(
                not isinstance(k, str)
                or not k
                or not isinstance(v, Footprint)
                or type(v.ram_bytes) is not int
                or v.ram_bytes <= 0
                or type(v.reload_ms) is not int
                or v.reload_ms < 0
                for k, v in profiles.items()
            )
        ):
            raise InvalidInputError("Invalid demand history configuration")
        self._profiles = dict(profiles)
        self._recent: deque[str] = deque(maxlen=window)
        self._min = min_transitions
        self._percent = minimum_percent

    def record(self, worker: str) -> None:
        """Record one actual admitted request, never a speculative load."""
        if not isinstance(worker, str) or worker not in self._profiles:
            raise InvalidInputError("Unknown benchmark deployment")
        self._recent.append(worker)

    def forecast(self) -> Forecast:
        counts = Counter(self._recent)
        following = Counter(b for a, b in pairwise(self._recent) if a == self._recent[-1])
        total = sum(following.values())
        matches = max(following.values(), default=0)
        candidate = None
        if total >= self._min and 100 * matches >= self._percent * total:
            candidate = following.most_common(1)[0][0]
        # Relative demand over one window, with one prior observation per
        # worker. A cold or recently unused deployment retains some value.
        return Forecast({k: 1 + counts[k] for k in self._profiles}, candidate, matches, total)

    def _weighted(self) -> dict[str, Footprint]:
        weights = self.forecast().weights
        return {k: replace(p, expected_requests=weights[k]) for k, p in self._profiles.items()}

    def admit(
        self,
        requested: str | None,
        *,
        reserve_bytes: int,
        budget_bytes: int,
        inspect: Callable[[], Snapshot],
        load: Callable[[str], None],
        unload: Callable[[str], None],
    ) -> Admission:
        """The caller selects the worker first. Learn only after RAM admission."""
        result = ensure_resident(
            requested,
            self._weighted(),
            reserve_bytes=reserve_bytes,
            budget_bytes=budget_bytes,
            inspect=inspect,
            load=load,
            unload=unload,
        )
        if result.ready and requested is not None:
            self.record(requested)
        return result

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
        """Optional idle-time action under exclusive ownership.

        Restrict to explicitly allowed workers. Protect all existing residents
        and roll back only the new load if the measured footprint overshoots.
        """
        if not isinstance(allowed, frozenset) or not allowed <= self._profiles.keys():
            raise InvalidInputError("Invalid preload permission set")
        name = self.forecast().next_worker
        if name is None or name not in allowed:
            return Admission(False, "withheld", (), 0, inspect().available_bytes)
        before = inspect()
        if before.busy:
            return Admission(False, "busy", (), 0, before.available_bytes)
        if name in before.loaded:
            return Admission(False, "already_resident", (), 0, before.available_bytes)

        def protected() -> Snapshot:
            state = inspect()
            return replace(state, busy=state.busy | frozenset(k for k in state.loaded if k != name))

        return ensure_resident(
            name,
            self._weighted(),
            reserve_bytes=reserve_bytes,
            budget_bytes=budget_bytes,
            inspect=protected,
            load=load,
            unload=unload,
        )
