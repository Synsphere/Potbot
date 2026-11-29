"""Actual Qt human controls with synthetic API responses; no live application claim."""

# ruff: noqa: E402
import copy
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from potbot.desktop_remote_applications import create_application_window
from potbot.desktop_settings import native_stylesheet
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.native_remote_app_ui import ApplicationAPI
from tests.unit.test_desktop_settings_qt import application as application
from tests.unit.test_desktop_settings_qt import capture, until


@pytest.fixture
def manager(application, tmp_path):
    api = ApplicationAPI()
    windows = []

    def make():
        window = create_application_window(
            None,
            api.client(),
            api.view["principalId"],
            api.connection,
            directory=tmp_path / "private/applications",
        )
        window.setStyleSheet(native_stylesheet("dark"))
        window.show()
        windows.append(window)
        until(lambda: window.job is None)
        assert window.view is not None
        return window

    yield make, api
    dispose_qt_widgets(windows)


def launch(window):
    assert not window.launch_button.isEnabled()
    window.confirm.setChecked(True)
    QTest.mouseClick(window.launch_button, Qt.MouseButton.LeftButton)
    until(lambda: window.job is None)


def test_launch_requires_confirmation_and_retains_original_review_before_http(manager):
    make, api = manager
    window = make()
    assert not api.commands and not window.launch_button.isEnabled()
    api.before_post = lambda value: (
        (_ for _ in ()).throw(AssertionError("Review not retained"))
        if value not in window.journal.load(api.view["workspaceId"], api.view["principalId"])
        else None
    )
    launch(window)
    assert (
        len(api.commands) == 1
        and window.sessions.topLevelItemCount() == 1
        and window.pending is None
    )
    first = copy.deepcopy(next(iter(api.commands.values()))["review"])
    window.close()
    restored = make()
    assert len(api.commands) == 1 and restored.pending is None
    assert (
        restored.sessions.topLevelItem(0).data(0, Qt.ItemDataRole.UserRole)["sessionId"]
        == first["requestId"]
    )
    capture(restored, "native-remote-application-manager-fixture")


def test_lost_launch_reply_recovers_same_command_without_an_automatic_second_launch(manager):
    make, api = manager
    window = make()
    api.lost = True
    launch(window)
    retained = copy.deepcopy(window.pending)
    assert retained and window.retry_button.isEnabled() and "PRIVATE" not in window.status.text()
    QTest.qWait(50)
    assert len(api.commands) == 1
    window.recover()
    until(lambda: window.job is None)
    assert window.pending is None and len(api.commands) == 1 and len(api.view["sessions"]) == 1
    assert [call[1] for call in api.calls if call[0] == "POST"] == [
        "application-commands",
        "application-status",
    ]


def test_detach_and_scope_invalidation_do_not_send_stop_but_stop_is_separate(manager):
    make, api = manager
    window = make()
    launch(window)

    class Viewer:
        closed = False

        def close(self):
            self.closed = True

    viewer = Viewer()
    window.viewer = viewer
    window.detach()
    assert viewer.closed and api.view["sessions"][0]["state"] == "running"
    window.sessions.setCurrentItem(window.sessions.topLevelItem(0))
    window.confirm.setChecked(True)
    QTest.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    until(lambda: window.job is None)
    assert api.view["sessions"][0]["state"] == "closed"
    assert [r["review"]["action"] for r in api.commands.values()] == ["launch", "stop"]
    count = len(api.calls)
    window.invalidate_scope()
    assert not window.launch_button.isEnabled() and not window.attach_button.isEnabled()
    QTest.mouseClick(window.launch_button, Qt.MouseButton.LeftButton)
    assert len(api.calls) == count
