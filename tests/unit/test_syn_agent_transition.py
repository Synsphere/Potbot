"""Public registration changes cannot reset identity or borrow a live Agent."""

from __future__ import annotations

import sys
from io import BytesIO
from types import SimpleNamespace

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.syn_release.agent import AgentSession
from potbot.syn_release.agent_transition import retain_enrollment_release
from potbot.syn_release.contracts import canonical


@pytest.fixture
def registration(tmp_path):
    if sys.platform != "linux":
        pytest.skip("Native Linux Agent registration ownership")
    directory = tmp_path / "agent"
    directory.mkdir(mode=0o700)
    state = directory / "home/syn"
    state.mkdir(mode=0o700, parents=True)
    (state / "agent.json").write_bytes(b"retained public Agent configuration")
    previous = {
        "profile": "potbot.syn-agent-registration/1",
        "agent_id": "existing-agent",
        "owner_uid": 24000,
        "expected_operator": "12" * 32,
        "configuration_sha256": "34" * 32,
        "manifest_sha256": "56" * 32,
        "installation": "runtime-old",
    }
    replacement = {**previous, "manifest_sha256": "78" * 32, "installation": "runtime-new"}
    path = directory / "deployment.json"
    path.write_bytes(canonical(previous))
    path.chmod(0o600)
    return path, previous, replacement


def test_reconciliation_retains_original_registration_and_state(registration):
    path, previous, replacement = registration
    state = path.parent / "home/syn/agent.json"
    original = state.read_bytes()
    retain_enrollment_release(path, previous, previous, replacement)
    assert path.read_bytes() == canonical(replacement)
    assert (
        path.parent / "release-transitions" / (previous["manifest_sha256"] + ".json")
    ).read_bytes() == canonical(previous)
    assert state.read_bytes() == original


@pytest.mark.parametrize(
    "field", ["agent_id", "owner_uid", "expected_operator", "configuration_sha256"]
)
def test_release_change_cannot_replace_identity_fields(registration, field):
    path, previous, replacement = registration
    replacement[field] = "changed"
    with pytest.raises(StateMismatchError, match="identity or scope"):
        retain_enrollment_release(path, previous, previous, replacement)
    assert path.read_bytes() == canonical(previous)
    assert not (path.parent / "release-transitions").exists()


@pytest.mark.parametrize("live", ["assignment.json", "home/syn/agent.sock"])
def test_assigned_or_live_agent_cannot_use_enrollment_reconciliation(registration, live):
    path, previous, replacement = registration
    (path.parent / live).write_bytes(b"owned existing state")
    with pytest.raises(StateMismatchError, match="assigned or live"):
        retain_enrollment_release(path, previous, previous, replacement)
    assert path.read_bytes() == canonical(previous)


def test_concurrent_registration_change_is_not_overwritten(registration):
    path, previous, replacement = registration
    changed = canonical({**previous, "owner_uid": 24001})
    path.write_bytes(changed)
    with pytest.raises(StateMismatchError, match="changed"):
        retain_enrollment_release(path, previous, previous, replacement)
    assert path.read_bytes() == changed


def test_recovery_operation_requires_an_explicit_admitted_session(monkeypatch):
    pipe = BytesIO()
    ordinary = AgentSession(SimpleNamespace(stdin=pipe))
    with pytest.raises(ScopeDeniedError):
        ordinary.exchange("recover", {})
    assert not pipe.getvalue()
    admitted = AgentSession(SimpleNamespace(stdin=pipe), handoff_recovery=True)
    monkeypatch.setattr(admitted, "read", lambda **_: {"retained": True})
    assert admitted.exchange("recover", {"grant": {}, "recovery": {}}) == {"retained": True}
    with pytest.raises(ScopeDeniedError):
        admitted.exchange("export-key")
