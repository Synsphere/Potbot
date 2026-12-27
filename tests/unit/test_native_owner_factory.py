"""Synthetic factory admission and partial-resource lifetime tests."""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError, StateMismatchError
from potbot.tools import native_owner_factory as module
from potbot.tools.native_owner_approvals import NativeOwnerScope


class Group:
    def __init__(self, events, name):
        self.events, self.name = events, name

    def retire(self, *, dispatch_fenced):
        assert dispatch_fenced
        self.events.append(f"retire-{self.name}")
        return True


class Display:
    def __init__(self, events, **kwargs):
        self.events = events
        self.group = kwargs["resources"]
        self.scope = kwargs["scope"]
        self.approved = kwargs["still_approved"]
        self.events.append("display-created")

    def start(self):
        assert self.approved()
        self.events.append("display-start")

    def fence_viewer(self):
        self.events.append("viewer-fence")

    def retire(self):
        self.events.append("display-retire")
        return self.group.retire(dispatch_fenced=True)


class Adapter:
    def __init__(self, events, **kwargs):
        self.events = events
        self.display, self.group = kwargs["display"], kwargs["cgroup"]
        assert self.display.group is not self.group
        self.events.append("adapter-created")

    def start(self, gateway, approved):
        assert gateway == Path("gateway") and approved()
        self.events.append("browser-start")
        return "synthetic-process"

    def healthy(self):
        return True

    def claim_viewer(self, scope):
        assert scope == self.display.scope
        self.events.append("viewer-claim")
        return "synthetic-connection"

    def retire(self):
        self.display.fence_viewer()
        self.group.retire(dispatch_fenced=True)
        return self.display.retire()


def factory_fixture(monkeypatch, *, fail_second=False, fail_display=False, qualified=True):
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(
        owner, uuid4(), uuid4(), "a" * 64, "fixture.example", ("fixture.example",)
    )
    events = []
    factory = module.QualifiedNativeOwnerRuntimeFactory(
        owner=owner,
        runtime=SimpleNamespace(),
        ledger=None,
        display_root=Path("/run/owner"),
        cgroup_root=Path("/sys/fs/cgroup/potbot-native-owner"),
        qualification=Path("/fixture/qualification"),
        qualification_sha256="a" * 64,
        join_sha256="b" * 64,
        xpra_sha256="c" * 64,
    )

    def require(candidate):
        assert candidate == scope
        events.append("qualification")
        if not qualified:
            raise CapabilityUnavailableError("missing authentic qualification")

    monkeypatch.setattr(factory, "require_qualified", require)
    groups = []

    def reserve(_):
        name = "display" if not groups else "browser"
        events.append(f"reserve-{name}")
        if name == "browser" and fail_second:
            raise CapabilityUnavailableError("synthetic constructor uncertain")
        result = Group(events, name)
        groups.append(result)
        return result

    def create_display(**kwargs):
        result = Display(events, **kwargs)
        if fail_display:

            def fail():
                events.append("display-failed")
                raise CapabilityUnavailableError("display failed")

            result.start = fail
        return result

    monkeypatch.setattr(module, "NativeOwnerCgroup", reserve)
    monkeypatch.setattr(module, "NativeOwnerDisplayLease", create_display)
    monkeypatch.setattr(module, "ScopedNativeOwnerProcess", lambda **kw: Adapter(events, **kw))
    return factory, scope, events


def test_reject_unqualified_before_any_resource_allocation(monkeypatch):
    factory, scope, events = factory_fixture(monkeypatch, qualified=False)
    with pytest.raises(CapabilityUnavailableError):
        factory.reserve(scope, still_approved=lambda: True)
    assert events == ["qualification"]


def test_lazy_one_use_reservation_and_two_independent_scopes(monkeypatch):
    factory, scope, events = factory_fixture(monkeypatch)
    reservation = factory.reserve(scope, still_approved=lambda: True)
    assert reservation.healthy()
    assert events == ["qualification"]
    with pytest.raises(StateMismatchError):
        factory.reserve(scope, still_approved=lambda: True)
    assert reservation.start(Path("gateway"), lambda: True) == "synthetic-process"
    assert events[-5:] == [
        "reserve-browser",
        "display-created",
        "display-start",
        "adapter-created",
        "browser-start",
    ]
    assert reservation.claim_viewer(scope) == "synthetic-connection"
    assert reservation.retire()
    assert events[-4:] == ["viewer-fence", "retire-browser", "display-retire", "retire-display"]
    assert not reservation.healthy()
    assert reservation.retire()


def test_failed_second_allocation_fences_known_group_and_preserves_uncertainty(monkeypatch):
    factory, scope, events = factory_fixture(monkeypatch, fail_second=True)
    reservation = factory.reserve(scope, still_approved=lambda: True)
    with pytest.raises(CapabilityUnavailableError):
        reservation.start(Path("gateway"), lambda: True)
    assert not reservation.retire()
    assert events[-1] == "retire-display"
    assert not reservation.healthy()
    with pytest.raises(StateMismatchError):
        factory.reserve(scope, still_approved=lambda: True)


def test_display_failure_retires_both_known_groups_without_browser_dispatch(monkeypatch):
    factory, scope, events = factory_fixture(monkeypatch, fail_display=True)
    reservation = factory.reserve(scope, still_approved=lambda: True)
    with pytest.raises(CapabilityUnavailableError):
        reservation.start(Path("gateway"), lambda: True)
    assert reservation.retire()
    assert events[-4:] == ["viewer-fence", "display-retire", "retire-display", "retire-browser"]
    assert "browser-start" not in events


def test_revocation_before_start_does_not_allocate(monkeypatch):
    factory, scope, events = factory_fixture(monkeypatch)
    approved = [True]
    reservation = factory.reserve(scope, still_approved=lambda: approved[0])
    approved[0] = False
    with pytest.raises(StateMismatchError):
        reservation.start(Path("gateway"), lambda: True)
    assert reservation.retire()
    assert events == ["qualification"]


def test_wrong_workspace_owner_rejected_before_host_inspection():
    owner = WorkspaceContext(uuid4(), uuid4())
    other = WorkspaceContext(owner.workspace_id, uuid4())
    candidate = NativeOwnerScope(
        other, uuid4(), uuid4(), "a" * 64, "fixture.example", ("fixture.example",)
    )
    factory = module.QualifiedNativeOwnerRuntimeFactory(
        owner=owner,
        runtime=SimpleNamespace(),
        ledger=None,
        display_root=Path("/run/owner"),
        cgroup_root=Path("/sys/fs/cgroup/potbot-native-owner"),
        qualification=Path("/fixture/qualification"),
        qualification_sha256="a" * 64,
        join_sha256="b" * 64,
        xpra_sha256="c" * 64,
    )
    with pytest.raises(ScopeDeniedError):
        factory.require_qualified(candidate)
