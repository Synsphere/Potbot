"""Home dispatch/result recovery with synthetic RPC and real effect authorization."""

import base64
import hashlib
import json
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller import remote_cog_dispatch as module
from potbot.controller.remote_cog_dispatch import RemoteCogDispatcher, RemoteCogOperation
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import IndeterminateExecutionError
from potbot.domain.remote_execution import TargetAuthority, effect_sha256
from potbot.domain.remote_workspaces import WorkspaceControlGrant
from potbot.domain.serialization import canonical_json
from potbot.tools.native_workspace_executor import NativeOperation


@pytest.fixture
def dispatch(monkeypatch):
    now, clock = datetime.now(UTC), [0.0]

    class Clock(datetime):
        @classmethod
        def now(cls, timezone=None):
            return now + timedelta(seconds=clock[0])

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(
        module,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        ),
    )
    monkeypatch.setattr(module, "native_client", lambda name: SimpleNamespace(MAX_PACKET=7168))
    actor = WorkspaceContext(uuid4(), uuid4())
    agent, target, source_node, target_node = (uuid4() for _ in range(4))
    operation = RemoteCogOperation(
        "syn://thing/remote-fixture-echo",
        "syn://type/remote-fixture-input",
        "syn://type/remote-fixture-output",
        NativeOperation(
            "12" * 32,
            "34" * 32,
            "56" * 32,
            "tool.execute",
            (str(Path(sys.executable).resolve()),),
            "78" * 32,
            120,
            64 * 1024**2,
            100,
        ),
        "9a" * 32,
    )
    task = {"capabilities": ["cog.execute:" + operation.operation_ref]}
    grant = WorkspaceControlGrant(
        uuid4(),
        target,
        actor.principal_id,
        actor.workspace_id,
        actor.principal_id,
        ("tool.execute", "workspace.inspect"),
        now + timedelta(hours=1),
    )
    current = [grant]
    lease = SimpleNamespace(
        job_id=uuid4(),
        contract_revision_id=uuid4(),
        episode_id=uuid4(),
        input={
            "agent_id": str(agent),
            "repository_state_id": str(uuid4()),
            "operation_ref": operation.operation_ref,
            "profile_sha256": "bc" * 32,
            "type_ref": operation.input_type_ref,
            "value": {"message": "fixture"},
        },
    )
    effects, published, dispatched = [], [], []
    authority = TargetAuthority(target, target_node, actor.workspace_id, source_node, "de" * 32)
    raw = canonical_json(
        {"type_ref": operation.output_type_ref, "value": {"text": "bounded fixture café " * 1800}}
    ).encode()
    calls, mode = [], {"value": "valid"}

    def call(method, params):
        calls.append(method)
        if method == "authority.update":
            from potbot.domain.serialization import content_hash

            return SimpleNamespace(
                result={
                    "grantSha256": content_hash(current[0].to_dict()),
                    "revision": current[0].revision,
                }
            )
        selected = params["effect"]
        authority.authorize(selected, authority.source_syn_sha256, current[0], now=Clock.now(UTC))
        effects.append(dict(selected))
        if method == "effect.admit":
            if mode["value"] == "lost-admit":
                raise OSError("PRIVATE uncertain publication")
            if mode["value"] == "revoked":
                current[0] = replace(grant, revoked=True, revision=2, revocation_generation=2)
            return SimpleNamespace(
                result={
                    "effectId": str(lease.job_id),
                    "state": "succeeded",
                    "outcome": {
                        "outputBytes": len(raw),
                        "outputSha256": hashlib.sha256(raw).hexdigest(),
                    },
                }
            )
        assert method == "effect.output"
        offset, length = params["offset"], params["length"]
        chunk = raw[offset : offset + length]
        if mode["value"] == "altered-output":
            chunk = b"x" * len(chunk)
        clock[0] += 2
        return SimpleNamespace(
            result={
                "effectId": str(lease.job_id),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
                "offset": offset,
                "data": base64.b64encode(chunk).decode(),
            }
        )

    def lookup(query, params):
        return SimpleNamespace(
            fetchone=lambda: (
                {"content_digest": operation.repository_sha256}
                if "repository_states" in query
                else {"content": task}
            )
        )

    @contextmanager
    def transaction(selected):
        assert selected == actor
        yield SimpleNamespace(execute=lookup)

    def mark(selected, original, **kwargs):
        assert selected == actor and original is lease
        assert kwargs["check_cog_grant"](None)["decision"] == "allow"
        dispatched.append(original.job_id)

    artifact = uuid4()

    def put(selected, content, media):
        assert selected == actor and media == "application/json" and content == raw
        published.append(json.loads(content))
        return {"id": artifact}

    route = SimpleNamespace(call=call)
    jobs = SimpleNamespace(
        database=SimpleNamespace(transaction=transaction),
        mark_dispatched=mark,
        cancelled=lambda *_: False,
    )
    runner = RemoteCogDispatcher(
        route=route,
        operations=(operation,),
        profile_sha256="bc" * 32,
        agents=frozenset({agent}),
        actor=actor,
        target_workspace_id=target,
        target_node_id=target_node,
        source_node_id=source_node,
        grant=lambda: current[0],
        artifacts=SimpleNamespace(put=put),
    )
    return runner, jobs, actor, lease, effects, published, dispatched, calls, mode, artifact, clock


def test_slow_terminal_output_refreshes_read_authority_without_renewing_finished_effect(dispatch):
    runner, jobs, actor, lease, effects, published, dispatched, calls, _mode, artifact, clock = (
        dispatch
    )
    result = runner.run(jobs, actor, lease, threading.Event())
    assert result == {"operation_id": str(lease.job_id), "artifact_id": str(artifact)}
    assert clock[0] > 25 and len(published) == 1 and dispatched == [lease.job_id]
    assert calls.count("effect.admit") == 1 and "effect.renew" not in calls
    assert len({value["leaseId"] for value in effects}) > 1
    assert len({effect_sha256(value) for value in effects}) == 1


@pytest.mark.parametrize("failure", ["lost-admit", "revoked", "altered-output"])
def test_uncertain_effect_revoked_control_and_changed_output_never_publish_a_result(
    dispatch, failure
):
    runner, jobs, actor, lease, _effects, published, dispatched, calls, mode, _artifact, _clock = (
        dispatch
    )
    mode["value"] = failure
    with pytest.raises(IndeterminateExecutionError) as caught:
        runner.run(jobs, actor, lease, threading.Event())
    assert "PRIVATE" not in str(caught.value)
    assert dispatched == [lease.job_id] and calls.count("effect.admit") == 1 and published == []
