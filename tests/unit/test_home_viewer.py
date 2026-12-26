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


def test_private_native_hub_presents_two_independent_windows(monkeypatch):
    import secrets
    import time

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    qt = pytest.importorskip("PySide6.QtWidgets")
    pytest.importorskip("PySide6.QtWebEngineWidgets")
    from potbot.desktop_remote_viewer import create_window_stream
    from potbot.desktop_remote_viewer_server import ViewerServer

    class FixtureServer(ViewerServer):
        def __init__(self, **kwargs):
            # Real packed hub and child-window JS, synthetic same-origin decoder
            # only. No upstream account, private ticket, or real input.
            kwargs["assets"].assets["xpra-html5/index.html"] = b"""<!doctype html><script>
const channel=new URLSearchParams(location.search).get('potbot_channel');
const sent=new Set();
addEventListener('message',async e=>{
 const d=e.data;if(e.source!==parent||e.origin!==location.origin||!d||
 d.type!=='potbot:xpra-control'||d.channel!==channel||d.action!=='frame'||sent.has(d.id))return;
 sent.add(d.id);const canvas=document.createElement('canvas');canvas.width=640;canvas.height=440;
 const ctx=canvas.getContext('2d');ctx.fillStyle=d.id==='xwin-1'?'#ff0000':'#00ff00';ctx.fillRect(0,0,640,440);
 const bitmap=await createImageBitmap(canvas);
 parent.postMessage({type:'potbot:xpra',channel,action:'frame',id:d.id,generation:1,
 sequence:1,full:true,x:0,y:0,width:640,height:440,surfaceWidth:640,surfaceHeight:440,bitmap},
 location.origin,[bitmap]);
});
setTimeout(()=>{parent.postMessage({type:'potbot:xpra',channel,action:'ready'},location.origin);
for(let i=1;i<=2;i++)parent.postMessage({type:'potbot:xpra',channel,action:'open',
id:'xwin-'+i,generation:1,title:'Fixture '+i,width:640,height:440,x:20,y:20},location.origin)
},400);</script>"""
            super().__init__(**kwargs)

    app = qt.QApplication.instance() or qt.QApplication([])
    host = qt.QMainWindow()
    host.setCentralWidget(qt.QWidget())
    host.resize(800, 600)
    host.show()
    epoch = secrets.token_hex(16)
    viewer = create_window_stream(
        host, WORK, "Private sign-in", epoch, FixtureServer, lambda: (None, {"guiEpoch": epoch})
    )
    try:
        deadline = time.monotonic() + 15
        while len(viewer.docks) < 2 and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert len(viewer.docks) == 2
        assert all(dock.isVisible() and dock.isFloating() for dock in viewer.docks.values())
        assert len({dock.winId() for dock in viewer.docks.values()}) == 2
        assert not viewer.pending
        # Read only the known synthetic frame pixels, not any real browser page.
        pixels = {}
        expected = {"xwin-1": "[255,0,0,255]", "xwin-2": "[0,255,0,255]"}
        deadline = time.monotonic() + 10
        while pixels != expected and time.monotonic() < deadline:
            for (identity, _generation), dock in viewer.docks.items():
                dock.view.page().runJavaScript(
                    "JSON.stringify(Array.from(document.querySelector('canvas')?.getContext('2d')"
                    "?.getImageData(0,0,1,1)?.data || []))",
                    lambda result, identity=identity: pixels.__setitem__(identity, result),
                )
            for _ in range(10):
                app.processEvents()
                time.sleep(0.01)
        assert pixels == expected
    finally:
        viewer.close()
        host.close()
        app.processEvents()
