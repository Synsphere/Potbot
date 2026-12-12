"""The display and its enclosing startup waiter must allow a slow cold boot."""

import pytest

from potbot import desktop_state, service
from potbot.tools import xpra_seamless


def test_display_waits_past_minute_but_has_a_hard_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(xpra_seamless.os, "getuid", lambda: 1000, raising=False)
    display = xpra_seamless.XpraSeamlessSession(tmp_path, ":411", tmp_path / "authority")
    assert 90 <= display.startup_timeout <= 180
    with pytest.raises(ValueError, match="timeout out of bounds"):
        xpra_seamless.XpraSeamlessSession(
            tmp_path, ":411", tmp_path / "authority", startup_timeout=181
        )


@pytest.mark.parametrize("failed", [True, False])
def test_guest_preparation_status_is_visible(tmp_path, failed):
    stage = "wsl-preparation-failed" if failed else "wsl-preparing"
    service._write_xpra_status(tmp_path, "workspace", stage, False)
    ready, detail, terminal = desktop_state._xpra_status(tmp_path / "xpra-status.json", "workspace")
    assert not ready and "WSL" in detail and terminal is failed
