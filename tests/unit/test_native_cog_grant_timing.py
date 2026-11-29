"""Dispatcher timing with public doubles; no native custody or guest is opened."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.cogs.contracts import CogRunContext, TypedCogValue
from potbot.controller import native_cog_dispatch as module
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import BudgetUnavailableError, IndeterminateExecutionError
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.pixelcue_cog import install_pixelcue
from potbot.tools.pixelcue_worker import REQUEST, RESULT


@pytest.mark.parametrize("admission", ["slow", "denied", "cancelled"])
def test_one_use_grant_is_not_spent_waiting_for_database_admission(
    admission, monkeypatch, tmp_path
):
    clock = [0.0]
    calls = []
    abort = threading.Event()
    actor = WorkspaceContext(uuid4(), uuid4())
    agent = uuid4()
    lease = SimpleNamespace(job_id=uuid4())
    operation = install_pixelcue(
        "d" * 64, ExecutionPolicy("a" * 64, "b" * 64, "c" * 64, "timing-double")
    )
    value = TypedCogValue(
        REQUEST, {"path": "media/page.jpg", "models": [], "max_frames": 1, "max_edge": 768}
    )
    invocation = CogRunContext("a" * 64, uuid4(), uuid4(), lease.job_id)

    def authorize(*_args):
        calls.append("authorize")
        return {"expires": clock[0] + 10}

    async def execute(*_args, syn_authorization):
        calls.append("execute")
        assert clock[0] < syn_authorization["expires"]
        return TypedCogValue(RESULT, {"public_fixture": True})

    def mark_dispatched(*_args, **_options):
        calls.append("mark")
        clock[0] += 12  # A deterministic delay beyond the real reference lifetime.
        if admission == "denied":
            raise BudgetUnavailableError("fixture budget refusal")
        if admission == "cancelled":
            abort.set()

    executor = SimpleNamespace(authorize_syn=authorize, execute=execute)
    dispatcher = module.NativeCogDispatcher(executor, (operation,), frozenset({agent}), "a" * 64)
    monkeypatch.setattr(
        dispatcher,
        "_prepare",
        lambda *_args: (SimpleNamespace(agent_id=agent), operation, value, invocation),
    )
    jobs = SimpleNamespace(
        database=object(), cancelled=lambda *_args: False, mark_dispatched=mark_dispatched
    )
    artifact_id = uuid4()
    monkeypatch.setattr(
        module,
        "load_workspace_sandbox",
        lambda *_args: SimpleNamespace(path=lambda _name: tmp_path),
    )
    monkeypatch.setattr(module, "LocalArtifactBackend", lambda path: path)
    monkeypatch.setattr(
        module,
        "ArtifactStore",
        lambda *_args: SimpleNamespace(put=lambda *_values: {"id": artifact_id}),
    )
    if admission == "denied":
        with pytest.raises(BudgetUnavailableError):
            dispatcher.run(jobs, actor, lease, abort)
        assert calls == ["mark"]
    elif admission == "cancelled":
        with pytest.raises(IndeterminateExecutionError):
            dispatcher.run(jobs, actor, lease, abort)
        assert calls == ["mark"]
    else:
        result = dispatcher.run(jobs, actor, lease, abort)
        assert result == {"operation_id": str(lease.job_id), "artifact_id": str(artifact_id)}
        assert calls == ["mark", "authorize", "execute"]
