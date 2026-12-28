"""Host lifecycle notifications, detached from real credentials and tray history."""

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot import vibeflow
from potbot.api.observability import EventLogger
from potbot.api.openai_compat import CompatibilityError, OpenAICompatibility, parse_chat
from potbot.controller.job_runner import HostedJobRunner
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import OperationCancelledError, RevisionConflictError
from potbot.domain.jobs import CODING_JOB
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers import ProviderCompleted, ProviderTextDelta, ProviderUsage


@pytest.fixture
def notices(monkeypatch):
    for name in ("POTBOT_VIBEFLOW", "VIBEFLOW_CUES", "VIBEFLOW_MOVES", "VIBEFLOW_PONDLES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POTBOT_PONDLE_TEXT", "0")
    messages = []

    def queue(**event):
        messages.append(event)
        return True

    def load(name):
        if name == "danceflow_vibeflow.cues":
            return SimpleNamespace(publish_cue=queue)
        if name == "danceflow_vibeflow.pondles":
            return SimpleNamespace(publish_pondle=queue)
        raise AssertionError(name)

    monkeypatch.setattr(vibeflow, "import_module", load)
    return messages


def exercise(model="potbot", *, finish="stop", tree=None, roles=("reasoning",)):
    class Provider:
        def __init__(self, *args, **kwargs):
            pass

        def stream(self, *args, **kwargs):
            yield ProviderTextDelta("private answer")
            if isinstance(finish, Exception):
                raise finish
            yield ProviderCompleted(finish, ProviderUsage(5, 2, 7))

        def close(self):
            pass

    entry = dict(provider="openai", model="fixture", roles=roles, generation_enabled=True)
    api = OpenAICompatibility(
        lambda _: {"models": [entry]},
        HostedPolicy(allow_prompt_disclosure=True, rules=(RateRule("openai", "fixture", 0, 0),)),
        SimpleNamespace(resolve=lambda _: "secret-credential"),
        client_factory=Provider,
        log=EventLogger(stream=StringIO(), log_content=True),
        reasoning_investigator=tree,
    )
    options = parse_chat(
        {"model": model, "messages": [{"role": "user", "content": "private question"}]}
    )
    return api.stream(WorkspaceContext(uuid4(), uuid4()), options, lambda _: None, "private id")


def test_individual_results_and_one_complete_workflow(notices):
    assert exercise().invocations == 3
    assert [n.get("kind", n.get("role")) for n in notices] == [
        "potbot.reasoning.started",
        "hypothesis_generator",
        "critic",
        "synthesizer",
        "potbot.reasoning.completed",
    ]
    assert notices[-1]["details"] == {"invocations": 3}
    assert len({n["result_id"] for n in notices if "result_id" in n}) == 3
    assert "private" not in repr(notices) and "secret" not in repr(notices)


def test_tree_has_one_boundary_even_with_internal_completion_events(notices):
    def run(**kwargs):
        kwargs["emit"]("reasoning.investigation.complete")
        kwargs["emit"]("reasoning.node.completed")
        return SimpleNamespace(
            text="private answer",
            finish_reason="stop",
            provider="openai",
            usage={},
            invocations=7,
            tree_path="private path",
            evidence_status="private outcome",
        )

    assert exercise(tree=SimpleNamespace(run=run)).invocations == 7
    assert [n["kind"] for n in notices] == [
        "potbot.reasoning.started",
        "potbot.reasoning.completed",
    ]
    assert notices[-1]["details"] == {"invocations": 7}
    assert "private" not in repr(notices)


def test_direct_results_do_not_finish_workflows(notices):
    assert exercise("openai/fixture").invocations == 1
    assert exercise("openai/fixture", roles=("coding",)).invocations == 1
    assert notices[0]["role"] == "reasoning"
    assert notices[1]["kind"] == "potbot.inference.completed"
    assert len(notices) == 2 and "private" not in repr(notices)


def test_cutoff_cancellation_and_failure_do_not_announce_success(notices):
    with pytest.raises(CompatibilityError):
        exercise(finish="length")
    with pytest.raises(OperationCancelledError):
        exercise(finish=OperationCancelledError("private cancellation"))
    with pytest.raises(RuntimeError):
        exercise("openai/fixture", finish=RuntimeError("private error"))
    assert [n["kind"] for n in notices] == [
        "potbot.reasoning.started",
        "potbot.inference.incomplete",
        "potbot.reasoning.failed",
        "potbot.reasoning.started",
        "potbot.reasoning.interrupted",
        "potbot.inference.failed",
    ]
    assert "private" not in repr(notices)


def test_logging_uses_literal_messages_only(notices):
    log = EventLogger(stream=StringIO(), log_content=True)
    for key in ("model.delta", "model.download", "service.console", "private.kind", "api.response"):
        log.emit(key, content="private answer")
    assert not notices
    for key in ("service.restart", "embedding.completed", "job.heartbeat_resumed", "server.ready"):
        log.emit(key, content="private prompt", run_id="private", reason="private", invocations=42)
        assert notices[-1]["kind"] == "potbot." + key and notices[-1]["details"] == {}
    assert len(notices) == 4 and "private" not in repr(notices)
    assert all(n["producer"] == "Potbot" and n["evidence"] == "metadata" for n in notices)


@pytest.mark.parametrize("key", ["POTBOT_VIBEFLOW", "VIBEFLOW_MOVES", "VIBEFLOW_CUES"])
def test_disabled_cues_do_not_start_a_dispatcher(notices, monkeypatch, key):
    monkeypatch.setenv(key, "0")
    assert not vibeflow.notify_event("service.restart")
    assert not notices


def test_queue_refusal_and_missing_dependency_do_not_change_answers(notices, monkeypatch, caplog):
    monkeypatch.setattr(
        vibeflow, "import_module", lambda _: SimpleNamespace(publish_cue=lambda **_: False)
    )
    assert not vibeflow.notify_event("inference.completed")

    def unavailable(_):
        raise ImportError("private dependency failure")

    monkeypatch.setattr(vibeflow, "import_module", unavailable)
    assert exercise().text == "private answer"
    assert "private" not in caplog.text
    assert not notices


@pytest.mark.parametrize(
    ("state", "stage", "kind"),
    [
        ("succeeded", "review", "coding.review"),
        ("succeeded", "question", "coding.question"),
        ("succeeded", "paused", "coding.paused"),
        ("failed", "exhausted", "coding.exhausted"),
        ("failed", "stale_source", "coding.stale_source"),
        ("cancelled", "review", "job.cancelled"),
        ("indeterminate", "question", "job.indeterminate"),
        ("failed", "private", "job.failed"),
    ],
)
def test_job_notification_only_after_successful_finish(notices, state, stage, kind):
    stored = {"state": state}
    lease = SimpleNamespace(job_type=CODING_JOB, job_id=uuid4())

    def finish(*args, **kwargs):
        assert not notices
        return stored

    jobs = SimpleNamespace(finish=finish, inspect=lambda *_: stored)
    runner = HostedJobRunner(jobs, None, logger=EventLogger(stream=StringIO()))
    assert runner._finish(None, lease, state, result={"finish_reason": stage}) == stored
    assert [n["kind"] for n in notices] == ["potbot." + kind]
    assert "private" not in repr(notices)

    def conflict(*args, **kwargs):
        raise RevisionConflictError("lease changed")

    jobs.finish = conflict
    assert runner._finish(None, lease, state) == stored
    assert len(notices) == 1


@pytest.mark.parametrize(("stage", "updated", "expected"), [(0, 1, 0), (2, 0, 0), (2, 1, 1)])
def test_only_the_winning_final_stage_announces_after_commit(notices, stage, updated, expected):
    @contextmanager
    def transaction(_):
        yield SimpleNamespace(execute=lambda *_: SimpleNamespace(rowcount=updated))
        assert not notices

    fake = SimpleNamespace(
        database=SimpleNamespace(transaction=transaction),
        _read=lambda *_: {"state": "completed" if stage == 2 else "active"},
        _view=lambda value: value,
    )
    actor = WorkspaceContext(uuid4(), uuid4())
    row = {"id": uuid4(), "stage_index": stage}
    answer = {"decision_id": str(uuid4()), "output_sha256": "a" * 64}
    RoutedReasoning._adopt(fake, actor, row, answer)
    assert [n["kind"] for n in notices] == ["potbot.reasoning.completed"] * expected

    @contextmanager
    def rollback(_):
        yield SimpleNamespace(execute=lambda *_: SimpleNamespace(rowcount=1))
        raise RuntimeError("commit failed")

    fake.database.transaction = rollback
    with pytest.raises(RuntimeError, match="commit failed"):
        RoutedReasoning._adopt(fake, actor, row, answer)
    assert len(notices) == expected


def test_cold_transport_imports_precede_the_ipc_startup_deadline(monkeypatch):
    calls = []

    def load(name):
        calls.append(name)
        return SimpleNamespace(ensure_service=lambda **kwargs: calls.append(kwargs))

    monkeypatch.setenv("VIBEFLOW_MOVES", "1")
    monkeypatch.setattr(vibeflow, "import_module", load)
    monkeypatch.setattr(
        vibeflow.threading, "Thread", lambda **kw: SimpleNamespace(start=kw["target"])
    )
    vibeflow.start_vibeflow()
    assert calls == [
        "danceflow_vibeflow.moves",
        "aiohttp.web",
        "socketio",
        "engineio.async_drivers.aiohttp",
        {"producer": "Potbot"},
    ]


def _socket_workflow():
    # Run in a fresh interpreter with short, private relative socket paths.
    # No account registry, GUI, model service or shared archive is involved.
    from danceflow_vibeflow import cues, moves, pondles
    from danceflow_vibeflow.moves_receiver import History, Receiver

    os.environ.update(
        VIBEFLOW_AUTOSTART="0",
        POTBOT_VIBEFLOW="1",
        POTBOT_PONDLE_TEXT="0",
        VIBEFLOW_MOVES="1",
        VIBEFLOW_CUES="1",
        VIBEFLOW_PONDLES="1",
    )
    directory = Path("ipc")
    moves.registry_dir = lambda: directory
    vibeflow.start_vibeflow()
    deadline = time.monotonic() + 60
    while (service := moves.current_service("Potbot")) is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert service is not None and service.started and service.tray_monitor is None
    history = History(Path("history"))
    receiver = Receiver(history, registry=directory, interval=0.05).start()
    try:
        assert service.cue_interested.wait(10) and service.pondle_interested.wait(10)
        assert exercise().invocations == 3
        assert cues.flush_cues(6) and pondles.flush_pondles(6)
        results = list(reversed(history.recent_pondles()))
        events = list(reversed(history.recent_cues()))
        assert [item["role"] for item in results] == [
            "hypothesis_generator",
            "critic",
            "synthesizer",
        ]
        assert all(item["text"] is None for item in results)
        assert [item["kind"] for item in events] == [
            "potbot.reasoning.started",
            "potbot.reasoning.completed",
        ]
        assert events[-1]["details"] == {"invocations": 3}
        assert all(item["instance_id"] == service.instance_id for item in results + events)
        assert len({item["sequence"] for item in results + events}) == 5
        assert receiver.status().error_count == 0
    finally:
        receiver.close()
        service.close()


def test_real_vibeflow_socket_and_receiver(tmp_path):
    roots = [
        str(Path(vibeflow.__file__).resolve().parents[1]),
        str(Path(__file__).resolve().parent),
    ]
    code = (
        f"import sys; sys.path[:0] = {roots!r}; "
        "from test_vibeflow_notifications import _socket_workflow; _socket_workflow()"
    )
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        cwd=tmp_path,
        check=True,
        timeout=150,
    )


def test_model_residency_progress_metadata_only_and_correlated(notices):
    op = "a" * 32
    assert vibeflow.notify_model_residency(op, "gpt-oss:20b", "gpu", "load", "started")
    assert vibeflow.notify_model_residency(op, "gpt-oss:20b", "gpu", "load", "completed")
    assert len(notices) == 2
    assert {n["kind"] for n in notices} == {"potbot.model.residency.progress"}
    assert notices[0]["subject"] == "gpt-oss:20b | GPU"
    assert notices[0]["details"]["progress"] == {
        "update_id": op,
        "revision": 0,
        "state": "running",
        "value": None,
        "maximum": None,
    }
    assert notices[1]["details"]["progress"] == {
        "update_id": op,
        "revision": 1,
        "state": "completed",
        "value": None,
        "maximum": None,
    }
    assert all(n["evidence"] == "metadata" for n in notices)
    assert vibeflow.notify_model_residency("b" * 32, "tiny:latest", "cpu", "unload", "uncertain")
    assert notices[-1]["details"]["progress"]["state"] == "uncertain"
    assert vibeflow.notify_model_residency(
        "c" * 32, "tiny:latest", "cpu", "load", "running", 42, revision=2
    )
    assert notices[-1]["details"]["progress"]["value"] == 42
    assert notices[-1]["details"]["progress"]["maximum"] == 100
    assert notices[-1]["evidence"] == "measurement"


@pytest.mark.parametrize(
    "args",
    [
        ("bad id", "model", "cpu", "load", "started", None),
        ("a" * 32, "private prompt with spaces", "cpu", "load", "started", None),
        ("a" * 32, "model", "other", "load", "started", None),
        ("a" * 32, "model", "cpu", "approve", "started", None),
        ("a" * 32, "model", "cpu", "load", "approved", None),
        ("a" * 32, "model", "cpu", "load", "started", True),
        ("a" * 32, "model", "cpu", "load", "started", 101),
        ("a" * 32, "model", "cpu", "load", "running", 20),
    ],
)
def test_model_residency_invalid_notification_not_published(notices, args):
    assert not vibeflow.notify_model_residency(*args)
    assert notices == []


def test_model_residency_notification_optout(notices, monkeypatch):
    monkeypatch.setenv("VIBEFLOW_CUES", "0")
    assert not vibeflow.notify_model_residency("a" * 32, "tiny:latest", "cpu", "load", "started")
    assert notices == []
