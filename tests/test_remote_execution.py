"""Direct target authority and effect identity tests, without native custody claims."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.remote_execution import TargetAuthority, effect_sha256, envelope
from potbot.domain.remote_workspaces import WorkspaceControlGrant
from potbot.domain.serialization import content_hash
from potbot.tools.remote_workspace_runner import control_lease


@pytest.fixture
def remote_effect():
    now = datetime.now(UTC)
    target, source, node, origin, principal = (uuid4() for _ in range(5))
    grant = WorkspaceControlGrant(
        uuid4(),
        target,
        principal,
        source,
        principal,
        ("tool.execute", "workspace.inspect"),
        now + timedelta(hours=1),
    )
    authority = TargetAuthority(target, node, source, origin, "12" * 32)
    work = {"request": "fixture-only"}
    selected = envelope(
        {
            "schema": "potbot.remote-effect/1",
            "effectId": str(uuid4()),
            "jobId": str(uuid4()),
            "agentId": str(uuid4()),
            "leaseId": str(uuid4()),
            "sourceWorkspaceId": str(source),
            "targetWorkspaceId": str(target),
            "sourceNodeId": str(origin),
            "targetNodeId": str(node),
            "principalId": str(principal),
            "grantId": str(grant.id),
            "grantRevision": 1,
            "revocationGeneration": 1,
            "grantSha256": content_hash(grant.to_dict()),
            "taskRevisionId": str(uuid4()),
            "taskSha256": "34" * 32,
            "installationSha256": "56" * 32,
            "environmentSha256": "78" * 32,
            "operationId": "90" * 32,
            "permission": "tool.execute",
            "input": work,
            "inputSha256": content_hash(work),
            "issuedAt": now.isoformat(),
            "expiresAt": (now + timedelta(seconds=25)).isoformat(),
        }
    )
    return authority, grant, selected, now


def test_current_direct_grant_and_native_sender_are_both_required(remote_effect):
    authority, grant, selected, now = remote_effect
    assert authority.authorize(selected, authority.source_syn_sha256, grant, now=now) == selected
    for sender in ("00" * 32, "unexpected-peer"):
        with pytest.raises(ScopeDeniedError):
            authority.authorize(selected, sender, grant, now=now)


@pytest.mark.parametrize(
    "field",
    [
        "sourceWorkspaceId",
        "targetWorkspaceId",
        "sourceNodeId",
        "targetNodeId",
        "principalId",
        "grantId",
    ],
)
def test_valid_foreign_identifiers_do_not_transfer_authority(remote_effect, field):
    authority, grant, selected, now = remote_effect
    changed = {**selected, field: str(uuid4())}
    with pytest.raises(ScopeDeniedError):
        authority.authorize(changed, authority.source_syn_sha256, grant, now=now)


def test_revocation_new_revision_and_expired_control_fence_old_work(remote_effect):
    authority, grant, selected, now = remote_effect
    for changed in (
        replace(grant, revoked=True),
        replace(grant, revision=2, revocation_generation=2),
    ):
        with pytest.raises(ScopeDeniedError):
            authority.authorize(selected, authority.source_syn_sha256, changed, now=now)
    with pytest.raises(ScopeDeniedError):
        authority.authorize(
            selected, authority.source_syn_sha256, grant, now=now + timedelta(seconds=26)
        )


def test_renewal_preserves_effect_identity_but_never_changes_work_or_installation(remote_effect):
    _authority, _grant, selected, now = remote_effect
    renewed = {
        **selected,
        "leaseId": str(uuid4()),
        "issuedAt": (now + timedelta(seconds=5)).isoformat(),
        "expiresAt": (now + timedelta(seconds=30)).isoformat(),
    }
    assert effect_sha256(renewed) == effect_sha256(selected)
    for field in ("environmentSha256", "installationSha256", "taskSha256", "operationId"):
        assert effect_sha256({**selected, field: "ab" * 32}) != effect_sha256(selected)
    with pytest.raises(InvalidInputError):
        envelope({**selected, "input": {"request": "changed"}})


@pytest.mark.parametrize(
    "field,value",
    [
        ("grantRevision", True),
        ("revocationGeneration", 0),
        ("permission", "shell.run"),
        ("input", "not an object"),
        ("sourceWorkspaceId", "none"),
    ],
)
def test_malformed_effects_are_rejected_before_admission(remote_effect, field, value):
    with pytest.raises(InvalidInputError):
        envelope({**remote_effect[2], field: value})


def test_read_only_inspection_lease_does_not_grant_tool_execution(remote_effect):
    authority, grant, selected, now = remote_effect
    names = {
        "leaseId",
        "sourceWorkspaceId",
        "sourceNodeId",
        "targetWorkspaceId",
        "targetNodeId",
        "principalId",
        "grantId",
        "grantRevision",
        "grantSha256",
        "revocationGeneration",
        "issuedAt",
        "expiresAt",
    }
    lease = {key: selected[key] for key in names}
    lease.update(schema="potbot.remote-control-lease/1", permission="workspace.inspect")
    control_lease(
        lease,
        authority,
        authority.source_syn_sha256,
        grant,
        permission="workspace.inspect",
        now=now,
    )
    with pytest.raises(ScopeDeniedError):
        control_lease(
            lease, authority, authority.source_syn_sha256, grant, permission="tool.execute", now=now
        )
