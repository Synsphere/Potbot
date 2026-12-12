"""WSL startup owns only its lifetime pipe, including on launch failure."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot import windows_core_runtime as core
from potbot.domain.errors import CapabilityUnavailableError
from potbot.syn_release import host


@pytest.mark.parametrize("exited", [True, False])
def test_guest_pipe_released_on_failure(monkeypatch, exited):
    process = Mock()
    process.poll.return_value = 1 if exited else None
    start = Mock(return_value=process)
    monkeypatch.setattr(core.subprocess, "Popen", start)
    monkeypatch.setattr(host, "windows_environment", lambda: {"SystemRoot": "test"})
    manager = SimpleNamespace(command=lambda exe, args: ["owned", exe, *args])
    with pytest.raises(CapabilityUnavailableError if exited else RuntimeError):
        with core._keep_guest_running(manager):
            assert not exited
            process.stdin.close.assert_not_called()
            raise RuntimeError("launch failed")
    assert start.call_args.args[0] == ["owned", "/usr/bin/cat"]
    assert start.call_args.kwargs["env"] == {"SystemRoot": "test"}
    process.stdin.close.assert_called_once_with()
    process.wait.assert_called_once_with(timeout=10)
