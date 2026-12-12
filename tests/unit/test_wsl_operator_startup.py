"""Cold WSL operator admission requires a successful, current health receipt."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux WSL runtime")


def test_operator_waits_for_real_attestation(monkeypatch):
    from potbot import wsl_core_runtime as core

    operator = Mock()
    operator.poll.return_value = None
    stopped = Mock()
    stopped.is_set.return_value = False
    elapsed = 0.0

    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds

    stopped.wait.side_effect = wait
    monkeypatch.setattr(core, "time", SimpleNamespace(monotonic=lambda: elapsed))
    attachment = Mock()
    fault = CapabilityUnavailableError("pending")
    attachment.require_healthy.side_effect = [fault] * 100 + [{}]
    core._await_operator(operator, attachment, stopped)
    assert elapsed == 25
    attachment.require_healthy.side_effect = ScopeDeniedError("identity")
    with pytest.raises(ScopeDeniedError):
        core._await_operator(operator, attachment, stopped)
    assert elapsed == 25
    attachment.require_healthy.side_effect = fault
    with pytest.raises(CapabilityUnavailableError, match="pending"):
        core._await_operator(operator, attachment, stopped)
    assert elapsed == 145
    stopped.is_set.return_value = True
    with pytest.raises(core._CoreStopped):
        core._await_operator(operator, attachment, stopped)
