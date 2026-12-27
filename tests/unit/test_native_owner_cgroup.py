"""No real cgroup mutation on ordinary development hosts."""

from pathlib import Path

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import native_owner_cgroup as group


@pytest.mark.parametrize(
    "value, expected", [(b"populated 0", False), (b"populated 1\nfrozen 0", True)]
)
def test_recursive_population(value, expected):
    assert group._populated(value) == expected


@pytest.mark.parametrize(
    "value",
    [b"", b"populated 2", b"populated 0\npopulated 1", b"populated 0 extra", b"frozen 0"],
)
def test_missing_or_ambiguous_population_is_rejected(value):
    with pytest.raises(CapabilityUnavailableError):
        group._populated(value)


@pytest.mark.parametrize("value", [b"max", b"-1", b"1 2", b"", b"9" * 21])
def test_non_numeric_metadata_rejected(value):
    with pytest.raises(CapabilityUnavailableError):
        group._number(value)


def synthetic_lease(monkeypatch, values):
    lease = group.NativeOwnerCgroup.__new__(group.NativeOwnerCgroup)
    lease._lock = group.threading.RLock()
    lease._closed = False
    lease._name = "owned-leaf"
    lease._fd, lease._root_fd = 1001, 1002
    monkeypatch.setattr(lease, "_check", lambda: None)
    monkeypatch.setattr(lease, "_read", lambda name: values[name])
    writes, removed = [], []
    monkeypatch.setattr(lease, "_write", lambda name, value: writes.append((name, value)))
    monkeypatch.setattr(group.os, "rmdir", lambda name, **kw: removed.append((name, kw)))
    monkeypatch.setattr(group.os, "close", lambda fd: None)
    return lease, writes, removed


def test_tighter_limit_never_raised_and_readback_required(monkeypatch):
    values = {"memory.max": b"12345"}
    lease, writes, _ = synthetic_lease(monkeypatch, values)
    lease._cap("memory.max", group.PHYSICAL_BYTES)
    assert not writes
    values["memory.max"] = b"max"
    with pytest.raises(CapabilityUnavailableError):
        lease._cap("memory.max", group.PHYSICAL_BYTES)
    assert writes == [("memory.max", f"{group.PHYSICAL_BYTES}\n".encode())]


def test_snapshot_fixed_numeric_metadata_and_enforced_limits(monkeypatch):
    values = {
        "memory.max": b"1000",
        "memory.swap.max": b"0",
        "pids.max": b"20",
        "cgroup.events": b"populated 1",
        "memory.current": b"100",
        "memory.peak": b"200",
        "pids.current": b"2",
    }
    lease, writes, _ = synthetic_lease(monkeypatch, values)
    assert lease.snapshot() == group.NativeOwnerResourceMetadata(True, 100, 200, 2)
    assert not writes
    values["memory.swap.max"] = b"1"
    with pytest.raises(CapabilityUnavailableError):
        lease.snapshot()


def test_retirement_requires_dispatch_fence_and_recursive_empty_receipt(monkeypatch):
    values = {"cgroup.events": b"populated 1"}
    lease, writes, removed = synthetic_lease(monkeypatch, values)
    assert not lease.retire(dispatch_fenced=False)
    assert not writes and not removed
    assert not lease.retire(dispatch_fenced=True, timeout=0)
    assert writes == [("cgroup.kill", b"1\n")] and not removed and not lease._closed
    values["cgroup.events"] = b"populated 0"
    assert lease.retire(dispatch_fenced=True)
    assert lease._closed and removed == [("owned-leaf", {"dir_fd": 1002})]
    assert lease.retire(dispatch_fenced=True)


def test_changed_custody_never_kills_or_removes(monkeypatch):
    lease, writes, removed = synthetic_lease(monkeypatch, {})

    def changed():
        raise CapabilityUnavailableError("mismatch")

    monkeypatch.setattr(lease, "_check", changed)
    assert not lease.retire(dispatch_fenced=True)
    assert not writes and not removed


def test_ordinary_directory_or_windows_never_admitted(tmp_path):
    with pytest.raises(CapabilityUnavailableError):
        group.NativeOwnerCgroup(Path(tmp_path) / "potbot-native-owner")


def test_join_claim_is_single_use_and_checks_empty_controls(monkeypatch):
    values = {
        "memory.max": b"1000",
        "memory.swap.max": b"0",
        "pids.max": b"20",
        "cgroup.events": b"populated 0",
        "memory.current": b"0",
        "memory.peak": b"0",
        "pids.current": b"0",
    }
    lease, writes, removed = synthetic_lease(monkeypatch, values)
    lease._root = Path("/fixture")
    lease._join_claimed = False
    monkeypatch.setattr(lease, "_open", lambda name, flags: 1003)
    assert lease._claim_join_path() == Path("/fixture/owned-leaf")
    with pytest.raises(CapabilityUnavailableError):
        lease._claim_join_path()
    assert not writes and not removed


def test_retirement_retries_only_transient_busy_after_custody_and_empty_check(monkeypatch):
    import errno

    lease, writes, _ = synthetic_lease(monkeypatch, {"cgroup.events": b"populated 0"})
    attempted = []
    checks = []
    monkeypatch.setattr(lease, "_check", lambda: checks.append(True))

    def busy_then_remove(name, **kwargs):
        attempted.append((name, kwargs))
        if len(attempted) == 1:
            raise OSError(errno.EBUSY, "synthetic kernel reference")

    monkeypatch.setattr(group.os, "rmdir", busy_then_remove)
    assert lease.retire(dispatch_fenced=True)
    assert len(attempted) == 2 and len(checks) >= 3 and not writes and lease._closed


def test_retirement_does_not_retry_unexpected_child(monkeypatch):
    import errno

    lease, _, _ = synthetic_lease(monkeypatch, {"cgroup.events": b"populated 0"})
    attempted = []

    def unexpected(name, **kwargs):
        attempted.append(name)
        raise OSError(errno.ENOTEMPTY, "synthetic unexpected child")

    monkeypatch.setattr(group.os, "rmdir", unexpected)
    assert not lease.retire(dispatch_fenced=True)
    assert len(attempted) == 1 and not lease._closed
