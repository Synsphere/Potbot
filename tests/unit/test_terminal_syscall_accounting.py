"""Verified task death is distinct from a lost or mismatched syscall continuation."""

from __future__ import annotations

import io
from collections import Counter

import pytest

from potbot.tools.gui_audit_verification import _terminal_syscalls
from potbot.tools.worker_audit import normal_group_waits, trace_tail
from potbot.tools.worker_telemetry import _reconcile_group_waits, _trace_events


def _parse(tmp_path, text):
    trace = tmp_path / "trace.11"
    trace.write_text(text)
    events, calls, integrity, timing = io.StringIO(), Counter(), {}, {}
    count = _trace_events(trace, 11, events, calls, integrity=integrity, timing=timing)
    return count, events.getvalue(), calls, integrity, timing


def test_pending_open_killed_without_return_remains_an_unknown_outcome(tmp_path):
    count, events, calls, integrity, timing = _parse(
        tmp_path,
        '1795990000.000001 openat(AT_FDCWD, "/private/input", O_RDONLY <unfinished ...>\n'
        "1795990000.000002 +++ killed by SIGKILL +++\n",
    )
    assert count == 0 and events == "" and calls == {}
    assert integrity == {"unpaired_syscalls": 0}
    assert timing["terminally_interrupted_syscalls"] == 1


@pytest.mark.parametrize(
    "tail",
    [
        "",
        "1795990000.000002 +++ exited with 0 +++\n",
        "1795990000.000002 +++ killed by SIGKILL +++ extra\n",
    ],
)
def test_missing_or_invalid_terminal_record_remains_incomplete(tmp_path, tail):
    _, _, _, integrity, timing = _parse(
        tmp_path, '1795990000.000001 read(3, "buffer", 12 <unfinished ...>\n' + tail
    )
    assert integrity["unpaired_syscalls"] == 1
    assert timing.get("terminally_interrupted_syscalls", 0) == 0


def test_mismatched_resume_is_not_hidden_by_a_later_terminal_signal(tmp_path):
    _, _, _, integrity, _ = _parse(
        tmp_path,
        '1795990000.000001 read(3, "buffer", 12 <unfinished ...>\n'
        "1795990000.000002 <... write resumed>) = 12 <0.000001>\n"
        "1795990000.000003 +++ killed by SIGKILL +++\n",
    )
    assert integrity["unpaired_syscalls"] > 0


def test_independent_verifier_requires_signal_matching_counts_and_unknown_outcomes():
    nodes = [
        {"exit": {"state": "signalled"}, "syscall_lifetime": {"terminally_interrupted_syscalls": 1}}
    ]
    receipt = {
        "terminally_interrupted_syscalls": 1,
        "file_index_completed_syscalls_only": True,
        "terminal_syscall_outcomes_unknown": True,
    }
    assert _terminal_syscalls(nodes, receipt) == 1
    for changed in [
        {**receipt, "terminally_interrupted_syscalls": 0},
        {**receipt, "file_index_completed_syscalls_only": False},
        {**receipt, "terminal_syscall_outcomes_unknown": False},
    ]:
        with pytest.raises(ValueError):
            _terminal_syscalls(nodes, changed)
    nodes[0]["exit"] = {"state": "exited", "code": 0}
    with pytest.raises(ValueError, match="terminal signal"):
        _terminal_syscalls(nodes, receipt)


def test_legacy_complete_audits_without_interrupted_calls_remain_valid():
    assert _terminal_syscalls([{"exit": {"state": "exited", "code": 0}}], {}) == 0


def _group_fixture():
    nodes = [
        {
            "pid": 10,
            "kind": "process",
            "exit": {"state": "exited", "code": 0},
            "kernel_exit_resources": {"pid": 10, "tgid": 10},
        },
        {
            "pid": 11,
            "kind": "thread",
            "parent_pid": 10,
            "exit": {"state": "exited", "code": 0},
            "kernel_exit_resources": {"pid": 11, "tgid": 10},
            "syscall_lifetime": {
                "unpaired_syscalls": 0,
                "terminally_interrupted_syscalls": 1,
                "group_exit_interrupted_syscalls": 1,
            },
        },
    ]
    tails = {
        10: b"1795990000.000020 exit_group(0) = ?\n1795990000.000023 +++ exited with 0 +++",
        11: b"1795990000.000010 poll([], 0, -1 <unfinished ...>) = ?\n1795990000.000022 +++ exited with 0 +++",
    }
    return nodes, tails


def test_normal_group_wait_requires_sealed_trace_and_kernel_identity():
    nodes, tails = _group_fixture()
    assert normal_group_waits(nodes, tails) == {11}
    receipt = {
        "terminally_interrupted_syscalls": 1,
        "file_index_completed_syscalls_only": True,
        "terminal_syscall_outcomes_unknown": True,
    }
    assert _terminal_syscalls(nodes, receipt, group_waits={11}) == 1
    with pytest.raises(ValueError, match="group-exit"):
        _terminal_syscalls(nodes, receipt)


@pytest.mark.parametrize(
    "reason", ["tgid", "parent", "leader", "call", "late", "terminal", "extra", "no_marker"]
)
def test_normal_group_wait_does_not_accept_unproven_cases(reason):
    nodes, tails = _group_fixture()
    if reason == "tgid":
        nodes[1]["kernel_exit_resources"]["tgid"] = 12
    elif reason == "parent":
        nodes[1]["parent_pid"] = 12
    elif reason == "leader":
        tails[10] = tails[10].replace(b"exit_group", b"exit")
    elif reason == "call":
        tails[11] = tails[11].replace(b"poll", b"recvmsg")
    elif reason == "late":
        tails[10] = tails[10].replace(b"000020", b"000025")
    elif reason == "terminal":
        tails[11] = tails[11].replace(b"exited with 0", b"exited with 1")
    elif reason == "extra":
        tails[11] += b" unexpected"
    elif reason == "no_marker":
        tails[11] = tails[11].replace(b"<unfinished ...>", b"")
    assert normal_group_waits(nodes, tails) == set()


def test_trace_tail_does_not_promote_partial_record():
    assert trace_tail(b"first incomplete\nsecond complete", truncated=True) == b"second complete"


def test_group_reconciliation_preserves_other_unmatched_calls():
    nodes, tails = _group_fixture()
    nodes[1]["syscall_lifetime"] = {"unpaired_syscalls": 1}
    per_pid = {"10": {"unpaired_syscalls": 1}, "11": {"unpaired_syscalls": 1}}
    integrity = {"unpaired_syscalls": 2, "other_fault": 1}
    _reconcile_group_waits({"tree_complete": True, "nodes": nodes}, per_pid, integrity, tails)
    assert integrity == {"unpaired_syscalls": 1, "other_fault": 1}
    assert per_pid["10"]["unpaired_syscalls"] == 1
    assert per_pid["11"]["group_exit_interrupted_syscalls"] == 1
    assert nodes[1]["syscall_lifetime"]["terminally_interrupted_syscalls"] == 1


@pytest.mark.parametrize("complete, mismatches", [(False, 1), (True, 2)])
def test_group_reconciliation_rejects_other_trace_gaps(complete, mismatches):
    nodes, tails = _group_fixture()
    per_pid = {"10": {"unpaired_syscalls": 0}, "11": {"unpaired_syscalls": mismatches}}
    integrity = {"unpaired_syscalls": mismatches}
    _reconcile_group_waits({"tree_complete": complete, "nodes": nodes}, per_pid, integrity, tails)
    assert integrity["unpaired_syscalls"] == mismatches
    assert "group_exit_interrupted_syscalls" not in per_pid["11"]


def test_independent_verifier_rejects_omitted_group_outcome():
    nodes, tails = _group_fixture()
    nodes[1]["syscall_lifetime"] = {}
    with pytest.raises(ValueError, match="omitted"):
        _terminal_syscalls(nodes, {}, group_waits=normal_group_waits(nodes, tails))
