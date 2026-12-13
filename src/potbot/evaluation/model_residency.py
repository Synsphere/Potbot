"""RAM admission for an exclusively owned, serial benchmark server.

The caller supplies deployment-pinned IDs, an already selected worker and
fresh local measurements. No routing grants or model downloads are made here.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction

from potbot.domain.errors import InvalidInputError, StateMismatchError


@dataclass(frozen=True, slots=True)
class Footprint:
    ram_bytes: int
    reload_ms: int
    expected_requests: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    available_bytes: int
    # Current working sets. Available bytes already exclude resident memory.
    loaded: Mapping[str, int]
    busy: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Admission:
    ready: bool
    reason: str
    evicted: tuple[str, ...]
    loads: int
    remaining_bytes: int


def _natural(n: int) -> bool:
    return type(n) is int and n >= 0


def ensure_resident(
    requested: str | None,
    profiles: Mapping[str, Footprint],
    *,
    reserve_bytes: int,
    budget_bytes: int,
    inspect: Callable[[], Snapshot],
    load: Callable[[str], None],
    unload: Callable[[str], None],
) -> Admission:
    """Ensure one worker fits both the pool limit and the host reserve.

    Invoke only under exclusive control. Callbacks must await completion.
    Re-read actual RAM after each action. Prefer evicting the idle model with
    the lowest expected reload time per byte reclaimed. A failed callback
    propagates, never automatically retrying a possibly completed operation.
    """
    profiles = dict(profiles)
    if (
        not _natural(reserve_bytes)
        or not _natural(budget_bytes)
        or not budget_bytes
        or requested is not None
        and requested not in profiles
        or any(
            not isinstance(k, str)
            or not k
            or not isinstance(p, Footprint)
            or not _natural(p.ram_bytes)
            or not p.ram_bytes
            or not _natural(p.reload_ms)
            or not _natural(p.expected_requests)
            for k, p in profiles.items()
        )
    ):
        raise InvalidInputError("Invalid deployment or memory budget")
    evicted: list[str] = []
    loads = 0

    def read(expected: set[str] | None = None) -> Snapshot:
        state = inspect()
        loaded = dict(state.loaded)
        if (
            not _natural(state.available_bytes)
            or not loaded.keys() <= profiles.keys()
            or not state.busy <= loaded.keys()
            or any(not _natural(n) or not n for n in loaded.values())
            or expected is not None
            and set(loaded) != expected
        ):
            raise StateMismatchError("Unexpected resident deployments or invalid memory reading")
        return Snapshot(state.available_bytes, loaded, frozenset(state.busy))

    state = read()

    def result(reason: str) -> Admission:
        return Admission(reason == "ready", reason, tuple(evicted), loads, state.available_bytes)

    def penalty(k: str) -> tuple[Fraction, int, str]:
        cost = profiles[k].expected_requests * profiles[k].reload_ms
        return Fraction(cost, state.loaded[k]), cost, k

    if requested is None:
        return result("withheld")
    while True:
        if requested in state.busy:
            return result("busy")
        missing = requested not in state.loaded
        needed = profiles[requested].ram_bytes if missing else 0
        sizes = {k: max(n, profiles[k].ram_bytes) for k, n in state.loaded.items()}
        deficit = max(
            sum(sizes.values()) + needed - budget_bytes,
            reserve_bytes + needed - state.available_bytes,
        )
        if deficit <= 0:
            if not missing:
                return result("ready")
            load(requested)
            loads += 1
            state = read(set(state.loaded) | {requested})
            continue
        candidates = set(sizes) - state.busy - {requested}
        # Never assume all forecast bytes can be reclaimed. If the request
        # cannot fit even after clearing idle workers, leave them untouched.
        if (
            sum(sizes[k] for k in candidates) < sum(sizes.values()) + needed - budget_bytes
            or sum(state.loaded[k] for k in candidates)
            < reserve_bytes + needed - state.available_bytes
        ):
            if loads:
                unload(requested)
                evicted.append(requested)
                state = read(set(state.loaded) - {requested})
            return result("insufficient_memory")

        victim = min(candidates, key=penalty)
        unload(victim)
        evicted.append(victim)
        state = read(set(state.loaded) - {victim})
