"""Exercise the actual runner finish and pinned CPU checks without a network."""

import io
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from potbot.api.observability import EventLogger
from potbot.controller.job_runner import HostedJobRunner
from potbot.domain.auth import WorkspaceContext
from potbot.domain.jobs import CODING_JOB
from potbot.models.providers.contracts import ProviderAPIError, ProviderRequest, ProviderSelection
from potbot.models.providers.ollama_cpu import ollama_cpu_events
from potbot.queue_telemetry import QueueTelemetry, observe_cpu


def row(start=1, end=2, arrival=0):
    return dict(
        created_at=f"2026-12-13T00:00:{arrival:02}+00:00",
        started_at=f"2026-12-13T00:00:{start:02}+00:00",
        finished_at=f"2026-12-13T00:00:{end:02}+00:00",
        state="succeeded",
        result={"content": "SECRET"},
    )


def context():
    return WorkspaceContext(uuid4(), uuid4())


def events(stream):
    return [
        json.loads(line.removeprefix("[Potbot] "))
        for line in stream.getvalue().splitlines()
        if '"queue.sample"' in line
    ]


def test_runner_with_real_provider_checks(monkeypatch):
    monkeypatch.setenv("POTBOT_QUEUE_TELEMETRY", "1")
    ctx = context()
    stream = io.StringIO()
    log = EventLogger(stream=stream, log_content=True)
    pin = "a" * 64
    calls = []
    clock = [10.0]
    monkeypatch.setattr(
        "potbot.models.providers.ollama_cpu.time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    model = "private:1b"

    def adapter(req):
        path = req.url.path
        calls.append(path)
        if path == "/api/chat":
            if not json.loads(req.content)["messages"]:
                clock[0] += 1.25
                return httpx.Response(200, json=dict(model=model, done=True, done_reason="load"))
            return httpx.Response(
                200,
                json=dict(
                    model=model,
                    done=True,
                    done_reason="stop",
                    message=dict(role="assistant", content="SECRET"),
                    prompt_eval_count=2,
                    eval_count=1,
                ),
            )
        entries = [] if len(calls) == 2 else [dict(name=model, digest=pin, size_vram=0)]
        return httpx.Response(200, json=dict(models=entries))

    def execute(*args):
        request = ProviderRequest(
            ProviderSelection("ollama", model),
            "SECRET",
            ollama_manifest_sha256=pin,
            max_output_tokens=10,
        )
        with httpx.Client(transport=httpx.MockTransport(adapter)) as client:
            list(ollama_cpu_events(client, request, lambda: False))
        return {"finish_reason": "stop"}

    lease = SimpleNamespace(
        job_type=CODING_JOB,
        generation=1,
        selected_models=[],
        job_id=uuid4(),
        lease_until=datetime.now(UTC) + timedelta(seconds=90),
    )
    values = iter([row(), row(8, 10, 5), row(12, 13, 9)])
    jobs = SimpleNamespace(
        claim=lambda *a, **kw: lease,
        cancelled=lambda *a: False,
        finish=lambda *a, **kw: next(values),
    )
    runner = HostedJobRunner(jobs, None, log, coding=SimpleNamespace(execute=execute))
    for _ in range(3):
        assert runner.run_once(ctx, "private-worker")["state"] == "succeeded"
    samples = events(stream)
    assert len(calls) == 7 + 4 + 4
    assert len(samples) == 3
    first, second, third = samples
    assert set(first) == {
        "timestamp",
        "event",
        "version",
        "queue_ms",
        "run_ms",
        "arrival_gap_ms",
        "already_queued",
        "first_cpu_slot",
        "first_cpu_warm",
        "first_load_ms",
        "warm_checks",
        "cold_checks",
        "load_ms",
        "succeeded",
    }
    for secret in [
        "SECRET",
        model,
        pin,
        str(lease.job_id),
        str(ctx.principal_id),
        str(ctx.workspace_id),
        "private-worker",
    ]:
        assert secret not in json.dumps(samples)
    assert first["first_cpu_warm"] is False and first["cold_checks"] == 1
    assert first["first_load_ms"] == first["load_ms"] == 1250 and first["arrival_gap_ms"] is None
    assert second["first_cpu_warm"] is True and second["first_load_ms"] is None
    assert first["first_cpu_slot"] == second["first_cpu_slot"] == 1
    assert second["queue_ms"] == second["arrival_gap_ms"] == 3000 and second["run_ms"] == 2000
    assert third["already_queued"] and third["arrival_gap_ms"] == 0
    monkeypatch.delenv("POTBOT_QUEUE_TELEMETRY")
    values = iter([row()])
    HostedJobRunner(jobs, None, log, coding=SimpleNamespace(execute=execute)).run_once(
        ctx, "worker"
    )
    assert events(stream) == samples


def test_scopes_retries_uncommitted_and_invalid_timestamps_break_continuity():
    stream = io.StringIO()
    telemetry = QueueTelemetry(EventLogger(stream=stream))
    a, b = context(), context()
    for owner, generation, value in [
        (a, 1, row()),
        (a, 2, row()),
        (a, 1, row()),
        (b, 1, row()),
        (b, 1, None),
        (b, 1, row()),
        (b, 1, row(5, 4)),
        (b, 1, row()),
    ]:
        with telemetry.job(owner, generation):
            if value:
                telemetry.finished(value)
    assert len(events(stream)) == 5
    assert all(s["first_cpu_slot"] is None and s["arrival_gap_ms"] is None for s in events(stream))


def test_multi_call_and_broken_sink():
    ctx = context()
    stream = io.StringIO()
    telemetry = QueueTelemetry(EventLogger(stream=stream))
    observe_cpu("ignored", load_ms=99)
    with telemetry.job(ctx, 1):
        observe_cpu("first", load_ms=None)
        observe_cpu("second", load_ms=120)
        telemetry.finished(row())
    (sample,) = events(stream)
    assert sample["warm_checks"] == sample["cold_checks"] == 1
    assert sample["first_cpu_warm"] and sample["load_ms"] == 120

    def broken(*args, **kwargs):
        raise OSError("unavailable")

    telemetry = QueueTelemetry(SimpleNamespace(emit=broken))
    with telemetry.job(ctx, 1):
        telemetry.finished(row())


def test_rejected_pin_is_never_a_warm_hit():
    stream = io.StringIO()
    telemetry = QueueTelemetry(EventLogger(stream=stream))
    request = ProviderRequest(
        ProviderSelection("ollama", "private:1b"),
        "SECRET",
        ollama_manifest_sha256="b" * 64,
        max_output_tokens=10,
    )

    def adapter(req):
        return httpx.Response(
            200, json=dict(models=[dict(name="private:1b", digest="a" * 64, size_vram=0)])
        )

    with (
        telemetry.job(context(), 1),
        httpx.Client(transport=httpx.MockTransport(adapter)) as client,
    ):
        with pytest.raises(ProviderAPIError):
            list(ollama_cpu_events(client, request, lambda: False))
        telemetry.finished(dict(row(), state="failed"))
    (sample,) = events(stream)
    assert sample["first_cpu_warm"] is None and sample["warm_checks"] == sample["cold_checks"] == 0
    assert not sample["succeeded"]
