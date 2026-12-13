"""Offline next-job timing audit. No model, service or storage callbacks."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.idle_preload import IdleDemandHistory, NetWait
from potbot.evaluation.model_residency import Footprint


@dataclass(frozen=True, slots=True)
class ShadowJob:
    """One serial observation. None means no recorded model start."""

    claimed_ms: int
    finished_ms: int
    worker: str | None


@dataclass(frozen=True, slots=True)
class ShadowScore:
    gaps: int
    forecasts: int
    matches: int
    timing_passes: int
    resident_skips: int
    hits: int
    misses: int
    saved_ms: int
    blocked_ms: int

    @property
    def net_ms(self) -> int:
        return self.saved_ms - self.blocked_ms


def shadow_wait(
    jobs: Iterable[ShadowJob],
    profiles: Mapping[str, Footprint],
    *,
    retain_last: bool,
    net_wait: NetWait | None = None,
) -> ShadowScore:
    """Evaluate a single uninterrupted trace using only prior observations.

    A claim may lag arrival. Treat finish-to-claim as available time in this
    scenario only. Score each opportunity independently against the next job,
    assuming sufficient RAM and permission. No speculative state carries over.
    An unlabelled job closes the gap and earns no credit for a forecast.
    """
    if type(retain_last) is not bool:
        raise InvalidInputError("Expected a residency assumption")
    profiles = dict(profiles)
    clock = 0
    history = IdleDemandHistory(
        profiles, clock_ms=lambda: clock, pending=lambda: False, net_wait=net_wait
    )
    gaps = forecasts = matches = passes = skips = hits = misses = saved = blocked = 0
    last = None
    previous = False
    for job in jobs:
        if (
            not isinstance(job, ShadowJob)
            or type(job.claimed_ms) is not int
            or type(job.finished_ms) is not int
            or not clock <= job.claimed_ms <= job.finished_ms
            or job.worker is not None
            and (not isinstance(job.worker, str) or job.worker not in profiles)
        ):
            raise InvalidInputError("Invalid or overlapping shadow job")
        if previous:
            # Freeze both decisions at the preceding finish before advancing time.
            candidate = history.forecast().next_worker
            timing = history.timing()
            gap = job.claimed_ms - clock
            gaps += 1
            if candidate is not None:
                forecasts += 1
                matches += int(candidate == job.worker)
                if timing.reason == "ready":
                    passes += 1
                    duration = profiles[candidate].reload_ms
                    if retain_last and candidate == last:
                        skips += 1
                    elif candidate == job.worker:
                        hits += 1
                        saved += min(gap, duration)
                    else:
                        misses += 1
                        if gap < duration:
                            blocked += duration - gap
                            if net_wait is not None:
                                blocked += net_wait.interruption_ms
        clock = job.claimed_ms
        history.arrival()
        if job.worker is not None:
            history.record(job.worker)
            last = job.worker
        clock = job.finished_ms
        history.idle()
        previous = True
    return ShadowScore(gaps, forecasts, matches, passes, skips, hits, misses, saved, blocked)
