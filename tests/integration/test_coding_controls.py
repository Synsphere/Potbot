"""Deterministic lifecycle faults on real PostgreSQL. No inference or host commands."""

import json
from uuid import UUID, uuid4

import pytest

from potbot.controller.home_coding import HomeCoding
from potbot.controller.job_runner import HostedJobRunner
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError, StateMismatchError
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.persistence.database import RepositoryStore
from potbot.tools.coding_sandbox import CodingSandbox
from potbot.tools.repository_snapshot import SnapshotProfile, _entry, _snapshot

pytestmark = pytest.mark.postgres


def test_coding_recovery_and_negative_admission(app_env, monkeypatch):
    c = app_env.context
    repo = RepositoryStore(app_env.db).create(
        c, name="demo", source_uri="workspace://repository/demo"
    )
    outside = RepositoryStore(app_env.db).create(c, name="host", source_uri="file:///outside")
    policy = HostedPolicy(
        rules=(RateRule("ollama", "test:1b", 0, 0, ("coding",), ollama_manifest_sha256="b" * 64),)
    )
    service = HomeCoding(app_env.db, policy)
    runner = HostedJobRunner(service.jobs, None, coding=service, job_types=("coding.run",))
    with pytest.raises(ScopeDeniedError):
        service.sandbox(c, outside["id"])
    snapshot = _snapshot(
        [_entry("app.py", 0o644, b"x=0\n", "file")],
        "1" * 40,
        "2" * 40,
        "committed",
        SnapshotProfile(),
        {},
    )
    monkeypatch.setattr(CodingSandbox, "capture", lambda self, tracked: (snapshot, []))
    attempts = []

    def check(self, snap, changes, diff, checks):
        attempts.append(diff)
        return [
            {
                "check": "unittest",
                "passed": bool(changes),
                "exit": int(not changes),
                "output": "checked",
            }
        ]

    monkeypatch.setattr(CodingSandbox, "verify", check)
    outputs = iter(
        [
            ("length", '{"tool":"apply_patch"'),
            ("stop", ""),
            ("stop", '{"tool":"ask_question","question":"One or two?"}'),
            ("stop", '{"tool":"apply_patch","path":"app.py","old":"x=0","new":"x=1"}'),
        ]
    )

    def respond(policy, b, prompt, cancelled):
        reason, text = next(outputs)
        if "app.py" in text:
            assert "One please" in prompt
        return text, {
            "reason": reason,
            "input_tokens": 50,
            "output_tokens": 10,
            "inference_ms": 100,
        }

    monkeypatch.setattr("potbot.controller.coding_loop.generate", respond)
    request = {
        "run": str(uuid4()),
        "repository": str(repo["id"]),
        "tracked": False,
        "revision": "1" * 40,
        "digest": snapshot.content_digest,
        "goal": "Fix x",
        "acceptance": "unit test passes",
        "model": "auto",
        "checks": ["unittest"],
    }
    with pytest.raises(StateMismatchError):
        service.start(c, {**request, "revision": "0" * 40})
    with pytest.raises(ScopeDeniedError):
        service.start(c, {**request, "model": "other"})
    result = service.start(c, request)
    run = UUID(result["id"])
    job = UUID(result["job"])
    with pytest.raises(RevisionConflictError):
        service.start(c, {**request, "goal": "a different goal"})
    raw = {
        "job_type": "coding.run",
        "episode_id": service.jobs.inspect(c, job)["episode_id"],
        "input": {"run": str(run), "binding": "a" * 64, "sequence": 0},
        "selected_models": [],
    }
    with pytest.raises(ScopeDeniedError):
        service.jobs.submit(c, raw, "generic-submit-denied")
    answered = runner.run_once(c, "coding-test")
    assert answered["result"]["finish_reason"] == "question"
    assert attempts == [""]
    assert service.inspect(c, run)["result"]["question"] == "One or two?"
    service.control(c, run, job, "answer", "One please")
    with pytest.raises(RevisionConflictError):
        service.control(c, run, job, "answer", "Two please")
    assert runner.run_once(c, "coding-test")["result"]["finish_reason"] == "review"
    result = service.inspect(c, run)
    assert len(attempts) == 2 and "+x=1" in attempts[1]
    assert len(result["result"]["usage"]) == 4
    assert "One please" not in json.dumps(result)
    new = service.start(c, {**request, "run": str(uuid4())})
    cancelled = service.control(c, UUID(new["id"]), UUID(new["job"]), "cancel")
    assert cancelled["jobState"] == "cancelled" and runner.run_once(c, "coding-test") is None
