"""Explicit release reconciliation for a retained, unassigned native Agent.

Only reviewed signed release pairs may change public installation pins. Syn
still owns the original identity, receiver, selection and recovery approval.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from potbot.domain.errors import ScopeDeniedError, StateMismatchError

from .contracts import Policy, canonical, digest, require_forward_upgrade
from .store import _directory, _sync_directory, _write_new, private_read

if TYPE_CHECKING:
    from .agent import SynAgentDeployment

# Populated only from the independently verified signed release handoff.
ENROLLMENT_RELEASE_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        (
            "bb496a73ebd9d37018f6274a6dc29e4e20f03b96b9ab4e687289dcf6a2ac9a6e",
            "8eaab4896e8a7d0561c8223d8e597f170d863e582387cd735ee2243daddac3bc",
        ),
        # Signed 0.11.3 adds an optional recovery path and journal vocabulary.
        # Both readers must still prove the same pre-transition native state.
        # No reverse pair is admitted after recovery events are committed.
        (
            "8eaab4896e8a7d0561c8223d8e597f170d863e582387cd735ee2243daddac3bc",
            "4547e234b8362ab8e258cc32a49c3ea7aa5a11c03a1bf6115799a81f3ace10ae",
        ),
    }
)


def enrollment_release(
    deployment: SynAgentDeployment, previous: Policy, candidate: dict[str, Any]
) -> dict[str, Any]:
    """Verify both immutable packages before entering the retained Syn session."""
    previous = Policy.parse(canonical(previous.value))
    require_forward_upgrade(previous, deployment.policy)
    pair = previous.manifest_sha256, deployment.policy.manifest_sha256
    if (
        previous.value["mode"] != "agent"
        or pair not in ENROLLMENT_RELEASE_PAIRS
        or "syn.agent-adoption-recovery/1" not in candidate["observed"]["runtime"]["api_profiles"]
    ):
        raise ScopeDeniedError(
            "Agent enrollment release pair requires explicit state qualification"
        )
    retained = deployment.store.verify(previous)
    if (
        retained["mode"] != "agent"
        or candidate["mode"] != "agent"
        or retained["observed"]["runtime"]["database_revision"]
        != candidate["observed"]["runtime"]["database_revision"]
    ):
        raise ScopeDeniedError("Agent enrollment release switch changes its mode or state schema")
    directory = deployment.root / deployment.agent_id.hex
    for path in (directory / "assignment.json", directory / "home/syn/agent.sock"):
        if path.exists() or path.is_symlink():
            raise StateMismatchError(
                "Enrollment reconciliation requires an unassigned stopped Agent"
            )
    return retained


def retain_enrollment_release(
    path: Path, previous: dict[str, Any], expected: dict[str, Any], replacement: dict[str, Any]
) -> None:
    """Change only release pins after Syn proves the same native configuration."""
    if previous != expected or private_read(path) != canonical(previous):
        raise StateMismatchError("Retained Agent enrollment registration changed")
    pins = {"manifest_sha256", "installation"}
    if set(previous) != set(replacement) or {
        k: v for k, v in previous.items() if k not in pins
    } != {k: v for k, v in replacement.items() if k not in pins}:
        raise StateMismatchError("Agent release reconciliation cannot change its identity or scope")
    digest(previous["manifest_sha256"])
    digest(replacement["manifest_sha256"])
    directory = path.parent
    for state in (directory / "assignment.json", directory / "home/syn/agent.sock"):
        if state.exists() or state.is_symlink():
            raise StateMismatchError("Agent became assigned or live during release reconciliation")
    history = directory / "release-transitions"
    _directory(history, create=True)
    old_pin = previous["manifest_sha256"]
    prior = history / (old_pin + ".json")
    if prior.exists() or prior.is_symlink():
        if private_read(prior) != canonical(previous):
            raise StateMismatchError(
                "Agent release history conflicts with its original registration"
            )
    else:
        _write_new(prior, canonical(previous))
    staged = directory / (uuid4().hex + ".registration")
    try:
        _write_new(staged, canonical(replacement))
        if private_read(path) != canonical(previous):
            raise StateMismatchError("Agent enrollment changed before release commit")
        os.replace(staged, path)
        _sync_directory(directory)
    finally:
        staged.unlink(missing_ok=True)
