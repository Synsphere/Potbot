"""Home receiver ownership, exact scope and authority fencing with route fixtures."""

import stat
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.syn_release import remote_broker
from potbot.syn_release.remote_broker import PROFILE, NativeRouteOwner
from tests.test_remote_execution import remote_effect as remote_effect


class UnknownFixture(Exception):
    pass


@pytest.fixture
def broker(remote_effect, monkeypatch):
    authority, grant, _effect, now = remote_effect
    monkeypatch.setattr(
        remote_broker, "native_client", lambda _: SimpleNamespace(OutcomeUnknown=UnknownFixture)
    )
    profile = SimpleNamespace(
        context=WorkspaceContext(authority.source_workspace_id, grant.principal_id),
        sha256="ab" * 32,
    )
    owner = NativeRouteOwner(profile, lambda: grant)
    seen = []

    def call(method, params):
        seen.append((method, params))
        return SimpleNamespace(result={"state": "observed"})

    owner.route = SimpleNamespace(
        last_proof={"expiresAt": (now + timedelta(seconds=25)).isoformat()},
        carrier=SimpleNamespace(exchange=lambda _: None),
        observe=lambda: None,
        call=call,
    )
    request = {
        "profile": PROFILE,
        "nonce": "12" * 32,
        "profileSha256": profile.sha256,
        "workspaceId": str(profile.context.workspace_id),
        "principalId": str(profile.context.principal_id),
        "operation": "call",
        "params": {"method": "effect.status", "params": {"effect": {"fixture": True}}},
    }
    return owner, request, grant, seen, now


def test_only_exact_installed_home_scope_can_enter_receiver(broker):
    owner, request, _grant, seen, _now = broker
    for name in ("profileSha256", "workspaceId", "principalId"):
        with pytest.raises(ScopeDeniedError):
            owner.handle({**request, name: "foreign"})
    assert seen == []
    assert owner.handle(request)["result"] == {"state": "observed"}
    assert [row[0] for row in seen] == ["effect.status"]


def test_worker_cannot_replace_target_authority_or_invoke_another_protocol(broker):
    owner, request, grant, seen, _now = broker
    forged = {**grant.to_dict(), "permissions": ["apps.input"]}
    for params in (
        {"method": "authority.update", "params": {"grant": forged}},
        {"method": "ssh.execute", "params": {"argv": ["id"]}},
    ):
        response = owner.handle({**request, "params": params})
        assert response["ok"] is False and response["result"] is None
    assert seen == []


def test_revocation_is_forwarded_and_no_new_effect_is_admitted(broker):
    owner, request, grant, seen, _now = broker
    revoked = replace(grant, revision=2, revocation_generation=2, revoked=True)
    owner.current_grant = lambda: revoked
    response = owner.handle(
        {**request, "params": {"method": "effect.admit", "params": {"effect": {}}}}
    )
    assert response["ok"] is False
    assert seen == [("authority.update", {"grant": revoked.to_dict()})]


def test_expired_readiness_and_unknown_reply_never_trigger_replay(broker):
    owner, request, _grant, seen, now = broker

    def lose(*_):
        seen.append("one_submission")
        raise UnknownFixture("PRIVATE diagnostic")

    owner.route.call = lose
    response = owner.handle(request)
    assert response["error"] == "outcome_unknown" and seen == ["one_submission"]
    assert "PRIVATE" not in str(response)
    owner.route.last_proof = {"expiresAt": (now - timedelta(seconds=1)).isoformat()}
    response = owner.handle(request)
    assert response["ok"] is False and seen == ["one_submission"]


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"uid": True, "gid": 100},
        {"uid": 0, "gid": 100},
        {"uid": 100, "gid": 0},
        {"uid": 100, "gid": 2**31},
        {"uid": 100, "gid": 101, "group": "any"},
    ],
)
def test_client_selection_cannot_implicitly_broaden_root_access(value):
    with pytest.raises(ScopeDeniedError):
        remote_broker.broker_access({"broker_client": value})


def test_default_profile_is_root_only_and_selected_client_requires_primary_credentials():
    default = remote_broker.broker_access({})
    assert default.socket_mode == 0o600 and default.directory_mode == 0o700
    assert default.allows(0, 0) and not default.allows(100, 100)
    selected = remote_broker.broker_access({"broker_client": {"uid": 100, "gid": 101}})
    assert selected.allows(100, 101) and selected.allows(0, 0)
    assert not selected.allows(102, 101) and not selected.allows(100, 102)


@pytest.mark.parametrize(
    "kind,mode", [("socket", stat.S_IFSOCK | 0o660), ("directory", stat.S_IFDIR | 0o710)]
)
def test_client_socket_and_parent_reject_changed_owner_group_or_permissions(kind, mode):
    selected = remote_broker.broker_access({"broker_client": {"uid": 100, "gid": 101}})
    check = selected.check_socket if kind == "socket" else selected.check_directory
    info = {"st_uid": 0, "st_gid": 101, "st_mode": mode}
    check(SimpleNamespace(**info))
    for change in (
        {"st_uid": 100},
        {"st_gid": 102},
        {"st_mode": mode | 0o002},
        {"st_mode": mode ^ 0o020},
        {"st_mode": mode ^ 0o010},
        {"st_mode": mode | stat.S_ISUID},
    ):
        with pytest.raises(ScopeDeniedError):
            check(SimpleNamespace(**{**info, **change}))
