"""Only the disposable heartbeat may skip a synchronous media flush."""

from unittest.mock import Mock

from potbot import core_runtime, service


def test_status_write_preserves_durable_policy_default(tmp_path, monkeypatch):
    sync = Mock()
    monkeypatch.setattr(core_runtime.os, "fsync", sync)
    service._write_xpra_status(tmp_path, "workspace", "starting", False)
    assert (tmp_path / "xpra-status.json").is_file()
    sync.assert_not_called()
    core_runtime._private_write(tmp_path / "policy.json", {"version": 1})
    sync.assert_called_once()
