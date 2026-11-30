"""Verified task death is distinct from a lost or mismatched syscall continuation."""

from __future__ import annotations

import io
from collections import Counter

import pytest

from potbot.tools.gui_audit_verification import _terminal_syscalls
from potbot.tools.worker_telemetry import _trace_events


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
