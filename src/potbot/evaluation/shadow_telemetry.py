"""Replay one serial worker JSONL stream with python -m potbot.evaluation.shadow_telemetry FILE.

Only version 1 queue.sample events contribute. Output contains aggregate counts
and durations. Keep the original worker log private. Never combine workers.
"""

import argparse
import json
from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.idle_preload import IdleDemandHistory, NetWait
from potbot.evaluation.model_residency import Footprint
from potbot.evaluation.shadow_wait import ShadowScore


@dataclass(frozen=True, slots=True)
class ObservedScore:
    samples: int
    sequences: int
    failures: int
    pending: int
    no_cpu: int
    warm: int
    cold: int
    unknown_duration: int
    score: ShadowScore


def _natural(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _validate(row: Mapping[str, Any]) -> None:
    try:
        gap, queued = row["arrival_gap_ms"], row["already_queued"]
        slot, warm, duration = row["first_cpu_slot"], row["first_cpu_warm"], row["first_load_ms"]
        hits, loads, total = row["warm_checks"], row["cold_checks"], row["load_ms"]
        if (
            type(row["version"]) is not int
            or row["version"] != 1
            or type(row["succeeded"]) is not bool
            or not all(_natural(v) for v in (row["queue_ms"], row["run_ms"], hits, loads, total))
            or (gap is None and queued is not None)
            or (
                gap is not None
                and (not _natural(gap) or type(queued) is not bool or (queued and gap != 0))
            )
            or (loads == 0 and total != 0)
        ):
            raise ValueError
        if slot is None:
            if warm is not None or duration is not None or loads or hits:
                raise ValueError
        elif type(slot) is not int or not 1 <= slot <= 64 or type(warm) is not bool:
            raise ValueError
        elif warm:
            if not hits or duration is not None:
                raise ValueError
        elif (
            not loads
            or not _natural(duration)
            or duration > total
            or (loads == 1 and duration != total)
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise InvalidInputError("Invalid queue telemetry sample") from None


def _decision(
    workers: deque[str], gaps: deque[int], durations: dict[str, int], policy: NetWait | None
) -> tuple[str | None, str]:
    # Replay bounded history so a newly observed slot or load duration cannot
    # influence earlier decisions. RAM is never consulted by the timing gate.
    if not workers:
        return None, "withheld"
    clock = 0
    history = IdleDemandHistory(
        {k: Footprint(1, v, 1) for k, v in durations.items()},
        pending=lambda: False,
        clock_ms=lambda: clock,
        net_wait=policy,
    )
    for name in workers:
        history.record(name)
    for gap in gaps:
        history.idle()
        clock += gap
        history.arrival()
    history.idle()
    return history.forecast().next_worker, history.timing().reason


def replay_queue(
    events: Iterable[Mapping[str, Any]], *, net_wait: NetWait | None = None
) -> ObservedScore:
    """Score independent next-job opportunities using observed arrival gaps.

    A warm match earns zero. A cold match earns at most its measured first
    load. On misses the predicted slot's residency is unknown, so blocked_ms
    models a cold miss at the last positive duration observed for that slot.
    A missing CPU observation earns no credit. No future slot inventory,
    claim delay, or subsequent preparation in the same job enters the forecast.
    """
    workers: deque[str] = deque(maxlen=64)
    gaps: deque[int] = deque(maxlen=64)
    durations: dict[str, int] = {}
    samples = sequences = failures = pending = no_cpu = warm = cold = unknown = 0
    opportunities = forecasts = matches = passes = skips = hits = misses = saved = blocked = 0
    active = False
    for row in events:
        if row.get("event") != "queue.sample":
            continue
        _validate(row)
        samples += 1
        if not row["succeeded"]:
            failures += 1
            active = False
            continue
        gap = row["arrival_gap_ms"]
        slot = row["first_cpu_slot"]
        name = str(slot) if slot is not None else None
        if not active or gap is None:
            workers.clear()
            gaps.clear()
            durations.clear()
            sequences += 1
            active = True
        elif row["already_queued"]:
            pending += 1
        else:
            candidate, reason = _decision(workers, gaps, durations, net_wait)
            opportunities += 1
            if candidate is not None:
                forecasts += 1
                matches += int(candidate == name)
                unknown += int(reason == "unknown_duration")
                if reason == "ready":
                    passes += 1
                    if candidate != name:
                        misses += 1
                        remaining = durations[candidate] - gap
                        if remaining > 0:
                            blocked += remaining + (net_wait.interruption_ms if net_wait else 0)
                    elif row["first_cpu_warm"]:
                        skips += 1
                    else:
                        hits += 1
                        saved += min(gap, row["first_load_ms"])
            gaps.append(gap)
        if name is None:
            no_cpu += 1
        else:
            workers.append(name)
            durations.setdefault(name, 0)
            if row["first_cpu_warm"]:
                warm += 1
            else:
                cold += 1
                if row["first_load_ms"]:
                    durations[name] = row["first_load_ms"]
    return ObservedScore(
        samples,
        sequences,
        failures,
        pending,
        no_cpu,
        warm,
        cold,
        unknown,
        ShadowScore(opportunities, forecasts, matches, passes, skips, hits, misses, saved, blocked),
    )


def read_events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    for line in lines:
        try:
            row = json.loads(line.removeprefix("[Potbot] "))
            if not isinstance(row, dict) or not isinstance(row.get("event"), str):
                raise ValueError
        except (ValueError, RecursionError):
            raise InvalidInputError("Invalid worker log record") from None
        if row["event"] == "queue.sample":
            yield row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--net-wait", action="store_true", help="Use the expected savings rule")
    args = parser.parse_args()
    try:
        with args.log.open(encoding="utf-8") as stream:
            result = replay_queue(
                read_events(stream), net_wait=NetWait() if args.net_wait else None
            )
    except (OSError, UnicodeError, InvalidInputError):
        parser.error("Cannot read a valid version 1 worker log")
    if not result.samples:
        parser.error("No queue.sample events found")
    print(
        json.dumps(
            dict(
                policy="net" if args.net_wait else "fit",
                **asdict(result),
                net_ms_if_misses_cold=result.score.net_ms,
                net_ms_if_misses_warm=result.score.saved_ms,
            )
        )
    )


if __name__ == "__main__":
    main()
