"""Published release pins with synthetic state fixtures, never production custody."""

from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.syn_release import agent_transition, operator_transition
from potbot.syn_release.contracts import Policy, canonical


def policy(name):
    return Policy.parse(
        (Path(__file__).resolve().parents[2] / "scripts/fixtures" / name).read_bytes()
    )


def test_retained_agent_0111_can_select_signed_0113_before_native_session(tmp_path):
    previous = policy("syn-0.11.1-agent.json")
    target = policy("syn-0.11.3-agent.json")
    verified = []
    old = {"mode": "agent", "observed": {"runtime": {"database_revision": "fixture-state"}}}

    def verify(selected):
        verified.append(selected.fingerprint)
        return old

    deployment = SimpleNamespace(
        policy=target,
        root=tmp_path / "uncreated-agents",
        agent_id=uuid4(),
        store=SimpleNamespace(verify=verify),
    )
    candidate = {
        "mode": "agent",
        "observed": {
            "runtime": {
                "database_revision": "fixture-state",
                "api_profiles": ["syn.agent-adoption-recovery/1"],
            }
        },
    }
    assert agent_transition.enrollment_release(deployment, previous, candidate) is old
    assert verified == [previous.fingerprint]
    assert not deployment.root.exists()
    candidate["observed"]["runtime"]["database_revision"] = "different-state"
    with pytest.raises(ScopeDeniedError, match="state schema"):
        agent_transition.enrollment_release(deployment, previous, candidate)
    assert not deployment.root.exists()


@pytest.mark.skipif(os.name != "posix", reason="Private native operator registration")
@pytest.mark.parametrize("agree", [True, False])
def test_operator_0111_to_0113_compares_both_anchored_journals_before_commit(
    tmp_path, monkeypatch, agree
):
    previous = policy("syn-0.11.1-context-operator.json")
    target = policy("syn-0.11.3-context-operator.json")
    root = tmp_path / "operator"
    root.mkdir(mode=0o700)
    state = root / "syn-state"
    state.mkdir(mode=0o700)
    record = {
        "installation": "fixture-old",
        "manifest_sha256": previous.manifest_sha256,
        "base_public_key_hash": "12" * 32,
        "configuration_sha256": "34" * 32,
    }
    registration = root / "operator-registration.json"
    registration.write_bytes(canonical(record))
    registration.chmod(0o600)
    runtime = {"database_revision": "fixture-state"}
    deployment = SimpleNamespace(
        policy=previous,
        root=root,
        state_dir=state,
        registration=registration,
        store=object(),
        _supervisor_lock=lambda: nullcontext(),
        _registered=lambda: dict(record),
        _installation=lambda: (
            {"mode": "operator", "directory": "fixture-old", "observed": {"runtime": runtime}},
            Path("/fixture/old/python"),
        ),
    )
    selected = SimpleNamespace(
        _installation=lambda: (
            {"mode": "operator", "directory": "fixture-new", "observed": {"runtime": runtime}},
            Path("/fixture/new/python"),
        )
    )
    monkeypatch.setattr(operator_transition, "SynOperatorDeployment", lambda *args: selected)
    monkeypatch.setattr(operator_transition, "_preflight", lambda *args: "56" * 32)
    calls = []

    def preflight(owner, python, pinned):
        assert pinned == record
        calls.append(str(python))
        return "56" * 32, ("78" if owner is deployment or agree else "90") * 32

    monkeypatch.setattr(operator_transition, "_enrollment_preflight", preflight)
    if agree:
        result = operator_transition.switch_release(deployment, target)
        assert result["agent_activation_authorized"] is False
        assert registration.read_bytes() == canonical(
            {**record, "installation": "fixture-new", "manifest_sha256": target.manifest_sha256}
        )
        assert (
            root / "release-transitions" / (previous.manifest_sha256 + ".json")
        ).read_bytes() == canonical(record)
    else:
        with pytest.raises(StateMismatchError, match="anchored enrollment"):
            operator_transition.switch_release(deployment, target)
        assert registration.read_bytes() == canonical(record)
        assert not (root / "release-transitions").exists()
    assert calls == ["/fixture/old/python", "/fixture/new/python"]


def test_enrollment_recovery_cannot_borrow_an_0113_to_0111_downgrade(tmp_path):
    current = policy("syn-0.11.3-agent.json")
    old = policy("syn-0.11.1-agent.json")
    deployment = SimpleNamespace(policy=old, root=tmp_path / "untouched", agent_id=uuid4())
    with pytest.raises(ScopeDeniedError):
        agent_transition.enrollment_release(deployment, current, {})
    assert not deployment.root.exists()
