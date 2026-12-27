import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.native_owner_approvals import NativeOwnerApprovalInbox, NativeOwnerScope
from potbot.tools.native_owner_lifecycle import NativeOwnerLifecycle


class Process:
    def __init__(self):
        self.exited = False

    def poll(self):
        return 0 if self.exited else None


class Runtime:
    def __init__(self, events, *, clean=True):
        self.events = events
        self.process = Process()
        self.clean = clean
        self.live = True
        self.viewer = None

    def start(self, path, approved):
        assert path == Path("/fixture.sock") and approved()
        self.events.append("worker_start")
        return self.process

    def healthy(self):
        return self.live

    def claim_viewer(self, scope):
        if self.viewer is not None:
            raise ScopeDeniedError("viewer already claimed")
        self.viewer = type("Viewer", (), {"close": lambda _self: None})()
        self.events.append("viewer_claimed")
        return self.viewer

    def retire(self):
        self.events.append("runtime_retire")
        self.process.exited = True
        return self.clean


class Factory:
    def __init__(self, events, *, qualified=True, clean=True):
        self.events = events
        self.qualified = qualified
        self.runtime = Runtime(events, clean=clean)

    def require_qualified(self, scope):
        self.events.append("qualification")
        if not self.qualified:
            raise ScopeDeniedError("native renderer not qualified")

    def reserve(self, scope, *, still_approved):
        assert still_approved()
        self.events.append("reserve_exclusive")
        return self.runtime


class Gateway:
    path = Path("/fixture.sock")

    def __init__(self, events):
        self.events = events
        self.expired = False

    def start(self):
        self.events.append("gateway_start")

    def close(self):
        self.events.append("gateway_close")
        self.expired = True


class Channel:
    def __init__(self, events, *, good=True):
        self.events = events
        self.good = good

    def start(self, url, *, timeout):
        assert url == "https://example.com/login" and timeout >= 1
        self.events.append("fixed_receipt")
        return {"phase": "native_browser_process_started" if self.good else "other"}


def fixture(*, qualified=True, clean=True, good=True):
    events = []
    owner = WorkspaceContext(uuid4(), uuid4())
    scope = NativeOwnerScope(owner, uuid4(), uuid4(), "a" * 64, "example.com", ("example.com",))
    inbox = NativeOwnerApprovalInbox(owner)
    factory = Factory(events, qualified=qualified, clean=clean)
    gateway = Gateway(events)
    life = NativeOwnerLifecycle(
        inbox,
        scope,
        "https://example.com/login",
        factory,
        gateway_factory=lambda grant: gateway,
        channel_factory=lambda proc, gw: Channel(events, good=good),
    )
    return life, inbox, owner, events, factory


def decide(inbox, owner, row, decision="approve-opaque-host-scope"):
    return inbox.decide(owner, row["id"], row["revision"], row["scopeSha256"], decision)


def test_runtime_not_qualified_means_no_request_or_gateway():
    life, inbox, owner, events, _ = fixture(qualified=False)
    with pytest.raises(ScopeDeniedError):
        life.request()
    assert inbox.list(owner) == [] and events == ["qualification"]


def test_exact_approval_launches_once_and_revokes_egress_before_retirement():
    life, inbox, owner, events, _ = fixture()
    pending = life.request()
    assert events == ["qualification"]
    active = decide(inbox, owner, pending)
    assert active["state"] == "active"
    assert events == [
        "qualification",
        "qualification",
        "gateway_start",
        "reserve_exclusive",
        "worker_start",
        "fixed_receipt",
    ]
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, pending)
    revoked = decide(inbox, owner, active, "revoke-native-owner")
    assert revoked["state"] == "revoked"
    assert events[-2:] == ["gateway_close", "runtime_retire"]
    life.cancel()
    assert events.count("gateway_close") == events.count("runtime_retire") == 1


def test_bad_receipt_fences_gateway_and_runtime():
    life, inbox, owner, events, _ = fixture(good=False)
    pending = life.request()
    with pytest.raises(StateMismatchError, match="do not replay"):
        decide(inbox, owner, pending)
    assert events[-2:] == ["gateway_close", "runtime_retire"]
    assert not inbox.list(owner)
    with pytest.raises(StateMismatchError):
        decide(inbox, owner, pending)


def test_natural_exit_and_liveness_loss_retire_scope_without_login_claim():
    for natural in (True, False):
        life, inbox, owner, events, factory = fixture()
        active = decide(inbox, owner, life.request())
        assert active["state"] == "active"
        if natural:
            factory.runtime.process.exited = True
        else:
            factory.runtime.live = False
        deadline = time.monotonic() + 3
        while inbox.list(owner) and time.monotonic() < deadline:
            time.sleep(0.025)
        assert not inbox.list(owner)
        assert events[-2:] == ["gateway_close", "runtime_retire"]
        life.cancel()


def test_uncertain_runtime_cleanup_not_successful_revocation():
    life, inbox, owner, events, _ = fixture(clean=False)
    active = decide(inbox, owner, life.request())
    with pytest.raises(StateMismatchError, match="cleanup uncertain"):
        decide(inbox, owner, active, "revoke-native-owner")
    assert events[-2:] == ["gateway_close", "runtime_retire"]
    with pytest.raises(StateMismatchError):
        life.cancel()
    assert events.count("runtime_retire") == 1


def test_revoke_while_handshake_pending_closes_gateway_before_waiting():
    life, inbox, owner, events, _ = fixture()
    running, unblock = threading.Event(), threading.Event()

    class Delayed:
        def start(self, url, *, timeout):
            running.set()
            assert unblock.wait(3)
            return {"phase": "native_browser_process_started"}

    life._channel_factory = lambda *_: Delayed()
    pending = life.request()
    errors = []

    def approval():
        try:
            decide(inbox, owner, pending)
        except StateMismatchError:
            errors.append("approval")

    a = threading.Thread(target=approval)
    a.start()
    assert running.wait(2)
    (active,) = inbox.list(owner)
    assert active["state"] == "activating"
    result = []
    b = threading.Thread(
        target=lambda: result.append(decide(inbox, owner, active, "revoke-native-owner"))
    )
    b.start()
    deadline = time.monotonic() + 2
    while "gateway_close" not in events and time.monotonic() < deadline:
        time.sleep(0.025)
    assert "gateway_close" in events and "runtime_retire" not in events
    unblock.set()
    a.join(3)
    b.join(3)
    assert not a.is_alive() and not b.is_alive()
    assert errors == ["approval"] and result[0]["state"] == "revoked"
    assert events[-2:] == ["gateway_close", "runtime_retire"]


def test_viewer_requires_exact_active_owner_revision_and_is_one_use():
    life, inbox, owner, events, factory = fixture()
    pending = life.request()
    with pytest.raises(ScopeDeniedError):
        life.claim_viewer(owner, pending["id"], pending["revision"], pending["scopeSha256"])
    active = decide(inbox, owner, pending)
    other = WorkspaceContext(owner.workspace_id, uuid4())
    for actor, revision, digest in (
        (other, active["revision"], active["scopeSha256"]),
        (owner, pending["revision"], pending["scopeSha256"]),
        (owner, active["revision"], "f" * 64),
    ):
        with pytest.raises(ScopeDeniedError):
            life.claim_viewer(actor, active["id"], revision, digest)
    assert (
        life.claim_viewer(owner, active["id"], active["revision"], active["scopeSha256"])
        is factory.runtime.viewer
    )
    with pytest.raises(ScopeDeniedError):
        life.claim_viewer(owner, active["id"], active["revision"], active["scopeSha256"])
    assert events.count("viewer_claimed") == 1
    decide(inbox, owner, active, "revoke-native-owner")
    with pytest.raises(ScopeDeniedError):
        life.claim_viewer(owner, active["id"], active["revision"], active["scopeSha256"])
