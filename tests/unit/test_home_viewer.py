"""Local Home transport and Qt stream lifecycle."""

import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from potbot.api.home_viewer import forward, home_ticket
from potbot.api.native_applications import (
    ApplicationError,
    Applications,
    Inventory,
    create_applications_widget,
)
from potbot.desktop_state import WEB_UI_URL, XPRA_PORT

WORK = str(uuid4())
URL = f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/ws?ticket=" + "a" * 43
TICKET = {
    "workspaceId": WORK,
    "expiresInSeconds": 30,
    "transport": "xpra-native-binary",
    "wsUrl": URL,
}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"workspaceId": str(uuid4())},
        {"expiresInSeconds": 60},
        {"transport": "other"},
        {"wsUrl": URL + "&target=other"},
        {"wsUrl": URL.replace("127.0.0.1", "example.org")},
        {"wsUrl": URL[:-1]},
    ],
)
def test_ticket_is_scoped_and_never_replayed(change):
    send = Mock(return_value=(200, json.dumps({**TICKET, **change}).encode()))
    client = Applications(lambda: WORK, send)
    if change:
        with pytest.raises(ApplicationError):
            home_ticket(client, WORK)
    else:
        assert home_ticket(client, WORK) == URL
    send.assert_called_once_with(
        "POST",
        WEB_UI_URL + "/api/ui/xpra/ticket",
        {"X-Potbot-Workspace": WORK, "Origin": WEB_UI_URL, "Accept": "application/json"},
        b"",
    )


def test_workspace_change_during_ticket_request():
    client = Applications(
        Mock(side_effect=[WORK, str(uuid4())]),
        Mock(return_value=(200, json.dumps(TICKET).encode())),
    )
    with pytest.raises(ApplicationError):
        home_ticket(client, WORK)


def test_only_binary_packets_cross():
    destination = Mock()
    stop = threading.Event()
    forward([b"first", "text", b"after"], destination, stop)
    destination.send.assert_called_once_with(b"first")
    destination.close.assert_called_once()
    stop.set()
    forward([b"late"], destination, stop)
    assert destination.send.call_count == 1


def test_home_windows_share_stream_and_close_on_scope_loss(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PySide6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    host = qt.QMainWindow()
    viewer = SimpleNamespace(
        closed=False,
        server=SimpleNamespace(connected=threading.Event()),
        docks={},
        show_windows=Mock(),
        close=Mock(),
    )
    factory = Mock(return_value=viewer)
    monkeypatch.setattr("potbot.api.home_viewer.open_home", factory)
    panel = create_applications_widget(host, empty_message="empty")
    try:
        assert not panel.windows.isEnabled()
        panel.online = True
        panel.display(Inventory(WORK, True, True, (), ()))
        panel.windows.click()
        panel.windows.click()
        factory.assert_called_once()
        viewer.show_windows.assert_called_once()
        viewer.server.connected.set()
        panel.update_view()
        assert "0 live windows" in panel.stream_status.text()
        panel.display(Inventory(str(uuid4()), True, True, (), ()))
        viewer.close.assert_called_once()
        assert panel.viewer is None and not panel.view_timer.isActive()
        panel.windows.click()
        viewer.server.connected.clear()
        panel.connect_deadline = 0
        panel.update_view()
        assert panel.viewer is None and "timed out" in panel.stream_status.text()
        panel.windows.click()
        panel.readiness(False, False)
        assert viewer.close.call_count == 3 and not panel.windows.isEnabled()
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()
