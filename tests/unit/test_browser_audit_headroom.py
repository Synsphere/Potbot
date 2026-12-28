"""Retire bounded browsers before audit loss; retain the genuine group fence."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.tools import xpra_app_sessions as sessions
from potbot.tools.worker_telemetry import WorkerMonitorSession


def app(identifier, *, expired=False, high=False, healthy=True, clean=True, browser=True):
    process = SimpleNamespace(code=None)
    process.poll = lambda: process.code
    recipe = SimpleNamespace(kind="controlled-browser" if browser else "terminal", title="fixture")
    item = sessions._App(identifier, recipe, process, "identity")
    item.audit = SimpleNamespace(
        healthy=healthy,
        trace_budget_near_limit=high,
        finish=Mock(return_value=clean),
        note_fence=Mock(),
    )
    if expired:
        item.approved_gateway = SimpleNamespace(expired=True, close=Mock())
    return item


def supervisor(items):
    s = object.__new__(sessions.XpraApplicationSupervisor)
    s._lock = threading.RLock()
    s._apps = {a.id: a for a in items}
    s._group_ids = set(s._apps)
    s._guard = SimpleNamespace(fenced=False, finish=Mock(), abandon=Mock())
    s._stop = SimpleNamespace(wait=Mock(side_effect=[False, True]))
    s.backend = SimpleNamespace(server=SimpleNamespace(environment=Mock()))
    s.agent_displays = None
    s.ai_monitor = None
    s.operator_attachment = None
    s.max_age_seconds = 3600
    s.browser_leases = SimpleNamespace(fence=Mock(), retired=Mock())

    def terminate(item, *, graceful=False):
        item.process.code = 0 if graceful else -15
        if item.approved_gateway is not None:
            item.approved_gateway.close()
            item.approved_gateway = None

    s._terminate = Mock(side_effect=terminate)
    return s


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("expired", "approval_expired"),
        ("high", "trace_budget_draining"),
    ],
)
def test_bounded_browser_retires_only_its_own_session(field, reason):
    bounded = app("a" * 32, **{field: True})
    other = app("b" * 32)
    s = supervisor([bounded, other])
    original_guard = s._guard
    s._watch()
    s._terminate.assert_called_once_with(bounded, graceful=True)
    bounded.audit.note_fence.assert_called_once_with(reason)
    bounded.audit.finish.assert_called_once_with(confirmed_stopped=True)
    assert bounded.audit_complete is True and not bounded.indeterminate
    assert other.process.poll() is None and not other.indeterminate
    assert s._guard is original_guard
    original_guard.finish.assert_not_called()
    s.browser_leases.fence.assert_called_once_with(bounded.id)
    s.browser_leases.retired.assert_called_once_with(bounded.id, process_stopped=True)


def test_failed_drain_still_fences_shared_group():
    bounded = app("a" * 32, high=True, clean=False)
    other = app("b" * 32)
    s = supervisor([bounded, other])
    guard = s._guard
    s._watch()
    assert s._terminate.call_args_list[0].kwargs == {"graceful": True}
    assert bounded.indeterminate and other.indeterminate
    assert other.process.poll() == -15
    assert guard.finish.call_args.kwargs["uncertain"] is True


def test_actual_audit_loss_is_never_treated_as_graceful_retirement():
    failed = app("a" * 32, high=True, healthy=False)
    other = app("b" * 32)
    historical = app("c" * 32)
    historical.process.code = 0
    historical.audit_complete = True
    s = supervisor([failed, other, historical])
    s._group_ids.remove(historical.id)
    s._watch()
    assert failed.indeterminate and other.indeterminate
    assert not historical.indeterminate
    assert all(not call.kwargs for call in s._terminate.call_args_list)
    assert historical.process.poll() == 0


def test_terminal_is_not_retired_by_browser_warning():
    terminal = app("a" * 32, high=True, browser=False)
    s = supervisor([terminal])
    s._watch()
    s._terminate.assert_not_called()


def test_hard_quota_remains_unchanged_and_warning_reserves_one_third():
    monitor = object.__new__(WorkerMonitorSession)
    monitor.config = SimpleNamespace(max_trace_bytes=256 * 1024 * 1024)
    monitor._last_trace_bytes = 170 * 1024 * 1024
    assert not monitor.trace_budget_near_limit
    monitor._last_trace_bytes = 171 * 1024 * 1024
    assert monitor.trace_budget_near_limit
    assert monitor.config.max_trace_bytes == 268435456
