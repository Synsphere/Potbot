"""Exercise durable checkpoint boundaries without running a model or a host command."""

import json
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller import coding_loop, coding_recovery
from potbot.controller.coding_recovery import (
    Status,
    WatchOwner,
    can_resume_edit,
    passed_all,
    reconcile_edit,
    watch,
)
from potbot.controller.home_coding import HomeCoding
from potbot.domain import coding_actions
from potbot.domain.coding_actions import Call, read_batch
from potbot.domain.errors import (
    OperationCancelledError,
    OperationTimeoutError,
    ScopeDeniedError,
    StateMismatchError,
)

EDIT = {"tool": "apply_patch", "path": "demo.py", "old": "x=0", "new": "x=0+1"}
LOST = {"state": "indeterminate", "error_code": "lease_expired", "cancellation_requested": False}


@pytest.fixture
def harness(monkeypatch):
    h = SimpleNamespace(
        context=SimpleNamespace(workspace_id=uuid4(), principal_id=uuid4()),
        job=uuid4(),
        run=uuid4(),
        episode=uuid4(),
        contract=uuid4(),
        events=[],
        prompts=[],
        attempts=[],
        plans=[EDIT],
        timeouts=0,
        stop=False,
        passed=True,
        reader=None,
        checkpoint={},
    )
    h.binding = dict(
        workspace=str(h.context.workspace_id),
        revision="c" * 40,
        digest="a" * 64,
        editable=["demo.py"],
        checks=["unittest"],
        goal="Fix x",
        acceptance="Pass tests",
        sandbox="here",
        tracked=False,
    )
    h.files = {"demo.py": "x=0\n", "other.py": "y=2\n"}
    h.snapshot = SimpleNamespace(
        content_digest=h.binding["digest"], manifest={"commit_id": h.binding["revision"]}
    )
    ledger = SimpleNamespace(reserve=lambda *a: {"id": uuid4()}, settle=lambda *a: None)
    monkeypatch.setattr(coding_loop, "BudgetLedger", lambda db: ledger)
    monkeypatch.setattr(coding_loop, "text_files", lambda snapshot: h.files.copy())

    def generate(policy, b, prompt, cancelled):
        h.prompts.append(json.loads(prompt))
        return json.dumps(h.plans.pop(0)), dict(
            reason="stop", input_tokens=2, output_tokens=3, inference_ms=1
        )

    monkeypatch.setattr(coding_loop, "generate", generate)

    def verify(snap, changes, diff, checks):
        h.attempts.append((changes, diff))
        if changes and h.timeouts:
            h.timeouts -= 1
            raise OperationTimeoutError("Verification timed out")
        ok = bool(changes and h.passed)
        return [{"check": "unittest", "exit": int(not ok), "passed": ok}]

    def save(state, event):
        h.checkpoint = json.loads(json.dumps(state))
        h.events.append(dict(event, sequence=len(h.events) + 1))
        if h.stop and event["stage"] == "settled" and "edit" in state:
            raise RuntimeError("lost after receipt")
        return False

    def run():
        lease = SimpleNamespace(
            input={"run": str(h.run)},
            job_id=h.job,
            episode_id=h.episode,
            contract_revision_id=h.contract,
        )
        sandbox = SimpleNamespace(
            confirm=lambda: None, capture=lambda tracked: (h.snapshot, []), verify=verify
        )
        jobs = SimpleNamespace(
            database=None, mark_dispatched=lambda *a: None, progress=lambda *a: None
        )
        return coding_loop.CodingLoop(
            jobs,
            h.context,
            lease,
            Event(),
            sandbox,
            SimpleNamespace(max_prompt_bytes=6000),
            h.binding,
            json.loads(json.dumps(h.checkpoint)),
            save,
            json.loads(json.dumps(h.events)),
            h.reader,
        ).run()

    def resume():
        service = HomeCoding(None, None)
        row = dict(
            id=h.run,
            episode_id=h.episode,
            contract_revision_id=h.contract,
            job_id=h.job,
            sequence=len(h.events),
            binding=h.binding,
            checkpoint=h.checkpoint,
        )
        service._row = lambda *a: row
        service.jobs.inspect = lambda *a: LOST
        service.events = lambda c, run, after: h.events[after:]
        service.inspect = lambda *a: {}

        def enqueue(c, run, episode, contract, binding, sequence, state, previous):
            assert previous == h.job and run == h.run and sequence == len(h.events)
            h.job = uuid4()
            h.checkpoint = state

        service._enqueue = enqueue
        service.control(h.context, h.run, h.job, "resume")
        return run()

    h.run_once = run
    h.resume = resume
    return h


def test_cold_restart_consumes_verified_result_once(harness):
    h = harness
    h.stop = True
    with pytest.raises(RuntimeError, match="lost after receipt"):
        h.run_once()
    assert can_resume_edit(h.checkpoint, LOST)
    h.stop = False
    assert h.resume() == "review"
    assert len(h.attempts) == 2 and len(h.prompts) == 1
    assert h.checkpoint["changes"] == {"demo.py": "x=0+1\n"}
    assert h.events[-1]["recovery"] == "saved_result"
    assert not can_resume_edit(h.checkpoint, LOST)


@pytest.mark.parametrize("timeouts", [1, 2])
def test_timeout_allows_only_one_fresh_candidate(harness, timeouts):
    h = harness
    h.timeouts = timeouts
    with pytest.raises(OperationTimeoutError):
        h.run_once()
    assert not h.checkpoint["changes"]
    if timeouts == 1:
        assert h.resume() == "review"
        assert h.events[-1]["recovery"] == "fresh_candidate"
    else:
        with pytest.raises(OperationTimeoutError):
            h.resume()
        assert not can_resume_edit(h.checkpoint, LOST)
    assert len(h.attempts) == 3 and h.attempts[1] == h.attempts[2]
    assert h.files == {"demo.py": "x=0\n", "other.py": "y=2\n"}
    assert len(h.prompts) == 1


def test_recovery_fences_stale_source_tampered_evidence_and_cancellation(harness):
    h = harness
    h.stop = True
    with pytest.raises(RuntimeError):
        h.run_once()
    assert not can_resume_edit(h.checkpoint, dict(LOST, cancellation_requested=True))
    assert not can_resume_edit(h.checkpoint, dict(LOST, state="running"))
    assert not can_resume_edit(h.checkpoint, dict(LOST, error_code="scope_denied"))
    with pytest.raises(StateMismatchError):
        reconcile_edit(h.files, h.checkpoint, ["syntax"], h.events)
    with pytest.raises(StateMismatchError):
        reconcile_edit(h.files, h.checkpoint, ["unittest"], h.events[:-1])
    original = h.events[-1]["intent"]
    h.events[-1]["intent"] = "changed"
    with pytest.raises(StateMismatchError):
        h.resume()
    h.events[-1]["intent"] = original
    h.stop = False
    h.snapshot.content_digest = "changed"
    assert h.resume() == "stale_source"
    assert len(h.attempts) == 2


def test_unsettled_reservation_cannot_unlock_a_retry(harness):
    h = harness
    h.timeouts = 1
    with pytest.raises(OperationTimeoutError):
        h.run_once()
    dispatch = h.events[-2]
    state = dict(h.checkpoint, stage="dispatch", pending=dispatch["operation"])
    row = dict(
        id=h.run,
        job_id=h.job,
        episode_id=h.episode,
        checkpoint=state,
        sequence=dispatch["sequence"],
        binding=h.binding,
    )
    service = HomeCoding(None, None)
    service.events = lambda *args: [dispatch]
    for status in ["reserved", "indeterminate", "released", "settled"]:
        conn = SimpleNamespace(
            execute=lambda *args, status=status: SimpleNamespace(
                fetchone=lambda: dict(status=status)
            )
        )
        service.db = SimpleNamespace(transaction=lambda c, conn=conn: nullcontext(conn))
        assert service._recoverable(h.context, row, LOST) == (status == "settled")


def test_stale_and_duplicate_edit_refresh_exact_candidate(harness):
    h = harness
    h.passed = False
    h.plans = [
        dict(EDIT, old="stale"),
        EDIT,
        EDIT,
        {"tool": "ask_question", "question": "What next?"},
    ]
    assert h.run_once() == "question"
    assert h.prompts[1]["files"]["demo.py"]["text"] == "x=0\n"
    assert h.prompts[3]["files"]["demo.py"]["text"] == "x=0+1\n"
    assert len(h.attempts) == 2 and h.checkpoint["diff"].count("+x=0+1") == 1


def test_incomplete_checks_never_reach_review():
    ok = {"check": "syntax", "passed": True, "exit": 0}
    assert not passed_all([], ["syntax"])
    assert not passed_all([ok], ["syntax", "unittest"])
    assert not passed_all([ok, ok], ["syntax", "unittest"])
    assert not passed_all([dict(ok, exit=1)], ["syntax"])
    assert not passed_all([dict(ok, exit=False)], ["syntax"])


def test_timeout_preserves_other_reads_and_pagination(monkeypatch):
    files = {"demo.py": "match\n" * 21}
    search = Call("a", "search_codebase", {"query": "match"})
    read = Call("b", "read_files", {"paths": ["demo.py"], "start": 1, "count": 1})
    first = read_batch([search], files, {}, [])[0]["result"]
    assert first["next"] == 20 and len(first["items"]) == 20
    tail = read_batch([Call("c", search.tool, dict(search.args, offset=20))], files, {}, [])[0][
        "result"
    ]
    assert tail == {"items": ["demo.py:21: match"], "next": None}
    clock = iter([0, 6])
    monkeypatch.setattr(coding_actions, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    a, b = read_batch([search, read], files, {}, [])
    assert a["id"] == "a" and a["error"] == "timeout"
    assert b["result"]["files"]["demo.py"]["text"] == "match\n"


def test_delayed_status_wakes_once_without_extra_inference(harness):
    h = harness
    h.plans = [{"tool": "watch_job"}, EDIT]
    polls = []

    def reader(owner, remaining):
        assert owner == WatchOwner(h.context.workspace_id, h.context.principal_id, h.run, h.job)
        polls.append(remaining)
        assert len(h.prompts) == 1
        done = len(polls) == 3
        return (
            Status(owner, "process", "p", "succeeded" if done else "running"),
            Status(owner, "service", "s", "ready" if done else "starting"),
            Status(owner, "ci", "private-name", "failed" if done else "queued"),
        )

    h.reader = reader
    assert h.run_once() == "review"
    assert len(h.prompts) == 2 and len(polls) == 3
    result = h.prompts[1]["latest"][0]["result"]
    assert result["outcome"] == "changed" and "private-name" not in json.dumps(result)
    assert {x["kind"]: x["state"] for x in result["statuses"]} == {
        "process": "succeeded",
        "service": "ready",
        "ci": "failed",
    }


def test_watch_rejects_foreign_changed_cancelled_and_late_results(monkeypatch):
    owner = WatchOwner(*(uuid4() for _ in range(4)))
    foreign = WatchOwner(owner.workspace, owner.principal, uuid4(), owner.job)
    abort = Event()

    def poll(reader, previous=None):
        return watch(owner, reader, lambda: None, abort, previous)

    with pytest.raises(ScopeDeniedError):
        poll(lambda *a: (Status(foreign, "ci", "1", "succeeded"),))
    previous = poll(lambda *a: (Status(owner, "ci", "1", "failed"),))["statuses"]
    with pytest.raises(StateMismatchError):
        poll(lambda *a: (Status(owner, "ci", "2", "succeeded"),), previous)

    def cancel(*args):
        abort.set()
        return (Status(owner, "ci", "1", "succeeded"),)

    with pytest.raises(OperationCancelledError):
        poll(cancel)
    abort.clear()
    clock = iter([0, 0, 6])
    monkeypatch.setattr(coding_recovery, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    assert poll(lambda *a: (Status(owner, "ci", "1", "succeeded"),)) == {
        "outcome": "timeout",
        "statuses": [],
    }


def test_bound_status_handles_reject_restarts_and_ci_reruns():
    owner = WatchOwner(*(uuid4() for _ in range(4)))
    unit = {"Id": "test.service", "InvocationID": "initial", "ActiveState": "active"}
    record = {
        "repository": {"full_name": "example/project"},
        "id": 7,
        "run_attempt": 1,
        "head_sha": "a" * 40,
        "status": "completed",
        "conclusion": "success",
    }
    reader = coding_recovery.OwnedChecks(
        owner,
        ("child", lambda left: 0),
        ("test.service", "initial", lambda left: unit),
        ("example/project", 7, 1, "a" * 40, lambda left: record),
    )
    assert [r.state for r in reader(owner, 1)] == ["succeeded", "active", "succeeded"]
    with pytest.raises(ScopeDeniedError):
        reader(WatchOwner(owner.workspace, owner.principal, owner.run, uuid4()), 1)
    with pytest.raises(OperationTimeoutError):
        reader(owner, 0)
    for key, value in [
        ("head_sha", "b" * 40),
        ("run_attempt", 2),
        ("run_attempt", True),
        ("id", 8),
        ("repository", {}),
        ("conclusion", None),
    ]:
        old = record[key]
        record[key] = value
        with pytest.raises(StateMismatchError):
            reader(owner, 1)
        record[key] = old
    unit["InvocationID"] = "replacement"
    with pytest.raises(StateMismatchError):
        reader(owner, 1)


def test_cold_resume_keeps_failed_candidate_for_repair(harness):
    h = harness
    h.stop = True
    h.passed = False
    with pytest.raises(RuntimeError):
        h.run_once()
    h.stop = False
    h.passed = True
    h.plans = [dict(EDIT, old="x=0+1", new="x=2")]
    assert h.resume() == "review"
    assert h.prompts[1]["files"] == {"demo.py": "x=0+1\n"}
    assert len(h.attempts) == 3 and h.checkpoint["changes"] == {"demo.py": "x=2\n"}
