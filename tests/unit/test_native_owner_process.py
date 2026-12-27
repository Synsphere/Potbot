"""Synthetic process and display contracts: no actual credentials or subprocesses."""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import StateMismatchError
from potbot.tools import native_owner_process as module
from potbot.tools.native_owner_approvals import NativeOwnerScope


class Group:
    def __init__(self, events):
        self.events = events
        self.populated = False
        self.can_retire = True

    def snapshot(self):
        return SimpleNamespace(populated=self.populated)

    def _claim_join_path(self):
        self.events.append("claim")
        assert not self.populated
        return Path("/scoped/leaf")

    def retire(self, *, dispatch_fenced):
        assert dispatch_fenced
        self.events.append("group_retire")
        return self.can_retire


class Display:
    def __init__(self, events, scope):
        self.events, self.scope = events, scope
        self.display = 321
        self.root = Path("/display")
        self.authority = self.root / "Xauthority"

    def healthy(self):
        return True

    def fence_viewer(self):
        self.events.append("viewer_fence")

    def retire(self):
        self.events.append("display_retire")
        return True


class Process:
    stdin = stdout = None

    def __init__(self, events):
        self.events = events
        self.exit = None

    def poll(self):
        return self.exit

    def terminate(self):
        self.events.append("terminate")

    def wait(self, *, timeout):
        self.events.append("reap")
        self.exit = 0
        return 0


def fixture(monkeypatch):
    events = []
    scope = NativeOwnerScope(
        WorkspaceContext(uuid4(), uuid4()),
        uuid4(),
        uuid4(),
        "a" * 64,
        "example.com",
        ("example.com",),
    )
    group, display = Group(events), Display(events, scope)
    process = Process(events)

    def plan(**kwargs):
        assert kwargs["workspace_id"] == scope.actor.workspace_id
        assert kwargs["session_id"] == scope.session
        assert kwargs["join_sha256"] == "b" * 64
        events.append("qualified_plan")
        return SimpleNamespace(argv=("fixed", "recipe"), pass_fds=(7, 8))

    def spawn(argv, **kwargs):
        assert argv == (str(module._JOIN), str(Path("/scoped/leaf")), "--", "fixed", "recipe")
        assert kwargs["stdin"] == module.subprocess.PIPE
        assert kwargs["stdout"] == module.subprocess.PIPE
        assert kwargs["stderr"] == module.subprocess.DEVNULL
        assert kwargs["pass_fds"] == (7, 8)
        assert kwargs["close_fds"] is True
        assert set(kwargs["env"]) == {"LANG", "PATH"}
        events.append("spawn")
        group.populated = True
        return process

    monkeypatch.setattr(module, "_require_join_pin", lambda pin: events.append("join_pin"))
    monkeypatch.setattr(module, "prepare_native_owner_launch", plan)
    monkeypatch.setattr(module.subprocess, "Popen", spawn)
    monkeypatch.setattr(module.os, "open", lambda *a, **kw: 8)
    monkeypatch.setattr(module.os, "close", lambda fd: events.append(f"close_{fd}"))
    # Windows import lacks O_CLOEXEC; production runs only on Linux.
    monkeypatch.setattr(module.os, "O_CLOEXEC", 0, raising=False)

    adapter = module.ScopedNativeOwnerProcess(
        scope=scope,
        display=display,
        cgroup=group,
        ledger=None,
        runtime=None,
        qualification=Path("/qual"),
        qualification_sha256="c" * 64,
        join_sha256="b" * 64,
        xpra_sha256="d" * 64,
    )
    return adapter, group, process, events


def test_join_before_handshake_and_retire_after_reap(monkeypatch):
    adapter, group, process, events = fixture(monkeypatch)
    assert adapter.healthy()
    assert adapter.start(Path("/gateway"), lambda: True) is process
    assert events[:5] == ["join_pin", "qualified_plan", "claim", "join_pin", "spawn"]
    assert events[5:7] == ["close_7", "close_8"]
    assert adapter.healthy()
    with pytest.raises(StateMismatchError):
        adapter.start(Path("/gateway"), lambda: True)
    assert adapter.retire()
    assert events[-4:] == ["terminate", "reap", "group_retire", "display_retire"]
    assert not adapter.healthy()


def test_revoked_before_dispatch_no_spawn(monkeypatch):
    adapter, group, process, events = fixture(monkeypatch)
    with pytest.raises(StateMismatchError):
        adapter.start(Path("/gateway"), lambda: False)
    assert events == []
    assert adapter.retire()
    assert events == ["viewer_fence", "group_retire", "display_retire"]


def test_unconfirmed_group_retirement_preserves_display(monkeypatch):
    adapter, group, process, events = fixture(monkeypatch)
    adapter.start(Path("/gateway"), lambda: True)
    group.can_retire = False
    assert not adapter.retire()
    assert "display_retire" not in events
    assert not adapter.healthy()
    group.can_retire = True
    assert adapter.retire()
    assert events[-1] == "display_retire"


def test_indeterminate_spawn_does_not_release_group_or_display(monkeypatch):
    adapter, group, process, events = fixture(monkeypatch)

    def fail(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(module.subprocess, "Popen", fail)
    with pytest.raises(OSError):
        adapter.start(Path("/gateway"), lambda: True)
    assert not adapter.retire()
    assert "group_retire" not in events and "display_retire" not in events


def test_changed_display_identity_blocks_dispatch(monkeypatch):
    adapter, group, process, events = fixture(monkeypatch)
    adapter._display.display += 1
    assert not adapter.healthy()
    with pytest.raises(module.CapabilityUnavailableError):
        adapter.start(Path("/gateway"), lambda: True)
    assert "spawn" not in events
