"""Exercise queue telemetry through the production encoder and shadow policies."""

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from potbot.api.observability import EventLogger
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.evaluation.idle_preload import NetWait
from potbot.evaluation.shadow_telemetry import main, read_events, replay_queue
from potbot.queue_telemetry import QueueTelemetry, observe_cpu


def trace(loads, gap=150):
    stream = io.StringIO()
    telemetry = QueueTelemetry(EventLogger(stream=stream))
    ctx = WorkspaceContext(uuid4(), uuid4())
    end = datetime.now(UTC)
    for pin, ms in loads:
        arrival = end + timedelta(milliseconds=gap)
        start = arrival + timedelta(seconds=2)
        end = start + timedelta(seconds=3)
        with telemetry.job(ctx, 1):
            if pin:
                observe_cpu(pin, load_ms=ms)
            telemetry.finished(
                dict(
                    created_at=arrival.isoformat(),
                    started_at=start.isoformat(),
                    finished_at=end.isoformat(),
                    state="succeeded",
                )
            )
    return list(read_events(stream.getvalue().splitlines()))


def history(gap=150):
    return trace([("a", 100)] + [("a", None)] * 5, gap)


def test_measured_load_cap_and_warm_credit():
    rows = history()
    warm = dict(rows[-1], cold_checks=1, load_ms=200)
    cold = dict(
        rows[0],
        arrival_gap_ms=70,
        already_queued=False,
        first_load_ms=40,
        load_ms=200,
        cold_checks=2,
    )
    result = replay_queue([*rows, warm, cold])
    assert (result.warm, result.cold) == (6, 2)
    assert result.score.timing_passes == 2 and result.score.resident_skips == 1
    assert result.score.hits == 1 and result.score.net_ms == 40
    assert replay_queue([*rows, dict(cold, arrival_gap_ms=10)]).score.saved_ms == 10


def test_same_history_different_outcome_no_lookahead():
    rows = history(60)
    cold = dict(rows[0], arrival_gap_ms=5, already_queued=False)
    miss = dict(cold, first_cpu_slot=2, load_ms=900, first_load_ms=900)
    assert replay_queue([*rows, cold]).score.timing_passes == 0
    hit = replay_queue([*rows, cold], net_wait=NetWait(10))
    wrong = replay_queue([*rows, miss], net_wait=NetWait(10))
    assert hit.score.net_ms == 5 and wrong.score.net_ms == -105
    assert wrong.score.misses == 1


def test_unknown_residency_and_cold_duration():
    rows = trace([("a", None)] * 6 + [("a", 100)])
    result = replay_queue(rows)
    assert result.unknown_duration > 0 and result.score.timing_passes == 0
    empty = trace([(None, None)])[0]
    result = replay_queue([*history(), dict(empty, arrival_gap_ms=20, already_queued=False)])
    assert result.no_cpu == 1 and result.score.misses == 1 and result.score.blocked_ms == 80


def test_pending_failure_and_sequence_reset():
    rows = history()
    queued = dict(rows[-1], already_queued=True, arrival_gap_ms=0)
    failed = dict(rows[-1], succeeded=False)
    result = replay_queue([*rows, queued, failed, rows[-1], *rows])
    assert (result.sequences, result.failures, result.pending) == (3, 1, 1)
    assert result.score.timing_passes == 0 and result.score.gaps == 10


@pytest.mark.parametrize(
    "patch",
    [
        dict(version=True),
        dict(version=2),
        dict(queue_ms=-1),
        dict(first_cpu_slot=True),
        dict(first_cpu_slot=65),
        dict(first_cpu_warm=None),
        dict(first_cpu_slot=None),
        dict(first_load_ms=False),
        dict(first_load_ms=101),
        dict(load_ms=101),
        dict(arrival_gap_ms=None, already_queued=False),
        dict(arrival_gap_ms=3, already_queued=True),
        dict(arrival_gap_ms=-1, already_queued=False),
        dict(cold_checks=0),
        dict(succeeded=1),
    ],
)
def test_invalid_samples(patch):
    with pytest.raises(InvalidInputError):
        replay_queue([dict(history()[0], **patch)])


def test_console_summary_is_aggregate_only(tmp_path, monkeypatch, capsys):
    log = tmp_path / "worker.jsonl"
    rows = [
        dict(event="model.delta", content="PRIVATE"),
        *history(),
        dict(history()[-1], content="PRIVATE"),
    ]
    log.write_text("\n".join(json.dumps(x) for x in rows), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["audit", str(log), "--net-wait"])
    main()
    output = capsys.readouterr().out
    assert "PRIVATE" not in output and "timestamp" not in output and "slot" not in output
    assert json.loads(output)["score"]["resident_skips"] == 1
    for bad in ['{"event":"other"}', '{"event":"queue.sample","content":"PRIVATE"}', "PRIVATE"]:
        log.write_text(bad, encoding="utf8")
        with pytest.raises(SystemExit) as error:
            main()
        assert error.value.code == 2 and "PRIVATE" not in capsys.readouterr().err
