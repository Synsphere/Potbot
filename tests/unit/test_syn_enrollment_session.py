"""Public/encrypted controller frames; fixture decisions are not native consent."""

from __future__ import annotations

import io
import json
import os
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


@pytest.mark.skipif(os.name == "nt", reason="Native Syn controller runs on POSIX, including WSL")
def test_controller_launch_preserves_canonical_authorization_class(monkeypatch, tmp_path):
    """A real child verifies Python module identity; no native custody is opened."""
    import subprocess
    import sys
    from contextlib import nullcontext

    package = tmp_path / "fixture" / "syn" / "operator"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (package / "enrollment_session.py").write_text(
        "import json,sys,time\n"
        "class EnrollmentAuthorization: pass\n"
        "def emit(value): print(json.dumps(value,sort_keys=True,separators=(',',':')),flush=True)\n"
        "def main():\n"
        " from syn.operator.enrollment_session import EnrollmentAuthorization as canonical\n"
        " assert isinstance(EnrollmentAuthorization(),canonical), 'duplicate authorization class'\n"
        " scope=json.loads(sys.stdin.readline())['scope']\n"
        " emit({'profile':'syn.operator-enrollment-controller/1',"
        "'operator_public_key_hash':'12'*32,'scope':scope,'expires_at':int(time.time())+300})\n"
        " frame=json.loads(sys.stdin.readline())\n"
        " assert frame['operation']=='agent-group-recover'\n"
        " emit({'canonical_authorization':True})\n"
        " sys.stdin.readline()\n"
        " return 0\n"
        "if __name__=='__main__': raise SystemExit(main())\n"
    )
    operator = SynOperatorDeployment.__new__(SynOperatorDeployment)
    operator.policy = SimpleNamespace(
        value={
            "required_profiles": [
                "syn.enrollment-session/1",
                "syn.operator-enrollment-controller/1",
            ],
            "required_capabilities": ["scoped-enrollment-session"],
        }
    )
    operator.policy_path = None
    operator.root = tmp_path
    operator.state_dir = tmp_path
    monkeypatch.setattr(operator, "_supervisor_lock", nullcontext)
    monkeypatch.setattr(
        operator, "_installation", lambda: ({"directory": "fixture"}, sys.executable)
    )
    monkeypatch.setattr(
        operator,
        "_registered",
        lambda: {
            "installation": "fixture",
            "base_public_key_hash": "12" * 32,
        },
    )
    monkeypatch.setattr(operator, "_environment", lambda: {})
    popen = subprocess.Popen
    children = []

    def launch(argv, **options):
        assert argv[1:4] == ["-I", "-B", "-c"]
        bootstrap = "import sys; sys.path.insert(0," + repr(str(package.parent.parent)) + ");"
        child = popen([*argv[:4], bootstrap + argv[4], *argv[5:]], **options)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", launch)
    with operator.enrollment_session({"public_fixture": True}) as session:
        assert session.exchange("agent-group-recover", {}) == {"canonical_authorization": True}
    assert len(children) == 1 and children[0].poll() is not None
