"""Public/encrypted controller frames; fixture decisions are not native consent."""

from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.syn_release.agent import AgentSession
from potbot.syn_release.enrollment_session import SynEnrollmentSession
from potbot.syn_release.operator import SynOperatorDeployment


def prepared(monkeypatch):
    pipe = io.BytesIO()
    session = SynEnrollmentSession(SimpleNamespace(stdin=pipe))
    scope = {"public_fixture": True}
    response = {
        "profile": "syn.operator-enrollment-controller/1",
        "operator_public_key_hash": "12" * 32,
        "scope": scope,
        "expires_at": int(time.time()) + 300,
    }
    monkeypatch.setattr(session, "read", lambda **_: response)
    session.begin(scope, expected_operator="12" * 32)
    return session, pipe


def test_exact_scope_opens_once_and_only_public_frames_cross_pipe(monkeypatch):
    session, pipe = prepared(monkeypatch)
    monkeypatch.setattr(session, "read", lambda **_: {"encrypted_fixture": True})
    assert session.exchange("agent-group-recover", {"receipt": {}}) == {"encrypted_fixture": True}
    assert [json.loads(line) for line in pipe.getvalue().splitlines()] == [
        {"scope": {"public_fixture": True}},
        {"operation": "agent-group-recover", "payload": {"receipt": {}}},
    ]
    assert b"token" not in pipe.getvalue()
    before = pipe.getvalue()
    with pytest.raises(ScopeDeniedError):
        session.begin({}, expected_operator="12" * 32)
    for operation in ("exec", "sign", "agent-group-rollover", "enrollment_begin"):
        with pytest.raises(ScopeDeniedError):
            session.exchange(operation)
    assert pipe.getvalue() == before


def test_lost_reply_fences_session_before_any_replay(monkeypatch):
    session, pipe = prepared(monkeypatch)

    def lost(**_):
        raise StateMismatchError("Synthetic reply lost after the write")

    monkeypatch.setattr(session, "read", lost)
    with pytest.raises(StateMismatchError):
        session.exchange("agent-seal", {"encrypted_fixture": True})
    before = pipe.getvalue()
    with pytest.raises(ScopeDeniedError):
        session.exchange("agent-seal", {"encrypted_fixture": True})
    assert pipe.getvalue() == before


def test_changed_native_scope_never_admits_operations(monkeypatch):
    pipe = io.BytesIO()
    session = SynEnrollmentSession(SimpleNamespace(stdin=pipe))
    monkeypatch.setattr(
        session,
        "read",
        lambda **_: {
            "profile": "syn.operator-enrollment-controller/1",
            "operator_public_key_hash": "12" * 32,
            "scope": {"different_fixture": True},
            "expires_at": int(time.time()) + 300,
        },
    )
    with pytest.raises(StateMismatchError):
        session.begin({"public_fixture": True}, expected_operator="12" * 32)
    before = pipe.getvalue()
    with pytest.raises(ScopeDeniedError):
        session.exchange("agent-grant", {})
    assert pipe.getvalue() == before


def test_source_policy_without_controller_capabilities_fails_before_host_effects():
    operator = SynOperatorDeployment.__new__(SynOperatorDeployment)
    operator.policy = SimpleNamespace(value={"required_profiles": [], "required_capabilities": []})
    with pytest.raises(ScopeDeniedError, match="explicit signed Syn"):
        with operator.enrollment_session({}):
            pytest.fail("Unqualified policy launched a native controller")


def test_initial_group_recovery_requires_explicit_agent_policy(monkeypatch):
    pipe = io.BytesIO()
    closed = AgentSession(SimpleNamespace(stdin=pipe))
    for operation in ("prepare-group-recovery", "adopt-group-recovery"):
        with pytest.raises(ScopeDeniedError):
            closed.exchange(operation, {})
    assert pipe.getvalue() == b""
    admitted = AgentSession(SimpleNamespace(stdin=pipe), initial_group_recovery=True)
    monkeypatch.setattr(admitted, "read", lambda **_: {"encrypted_fixture": True})
    assert admitted.exchange("prepare-group-recovery", {"receipt": {}})
    assert admitted.exchange("adopt-group-recovery", {"encrypted_fixture": True})
    assert len(pipe.getvalue().splitlines()) == 2
    with pytest.raises(ScopeDeniedError):
        admitted.exchange("exec")
