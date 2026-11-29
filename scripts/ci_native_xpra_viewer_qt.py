"""Actual Qt decoder and input; each receipt labels its disposable transport."""

from __future__ import annotations

import argparse
import json
import os
import queue
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.request import ProxyHandler, Request, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert os.environ.get("GITHUB_ACTIONS") == "true" and os.getuid() != 0
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    origin = os.environ["POTBOT_XPRA_CI_GATEWAY"]
    assert origin.startswith("http://127.0.0.1:") and origin.endswith("/")
    token = os.environ["POTBOT_XPRA_CI_TOKEN"]
    transport = build_opener(ProxyHandler({}))

    def call(operation, value=None):
        request = Request(
            origin + operation,
            data=json.dumps(value).encode() if value is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with transport.open(request, timeout=5) as response:
            return json.loads(response.read(65536))

    metadata = call("scope")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: F401

    from potbot import desktop_remote_viewer as implementation

    # Report only a type and public source line; never serialize the loopback
    # ticket, exception text, frame locals or decoder URLs.
    pump_file = Path(implementation.ViewerServer.handle.__code__.co_filename)
    idle_lines = {
        index
        for index, line in enumerate(pump_file.read_text().splitlines(), 1)
        if "channel.recv(timeout=" in line
    }

    def observe_pump(frame, event, argument):
        if event == "exception":
            exception = argument[0]
            if exception is not queue.Empty and not (
                exception is TimeoutError and frame.f_lineno in idle_lines
            ):
                print(
                    json.dumps(
                        {
                            "native_viewer_pump_exception": exception.__name__,
                            "source_line": frame.f_lineno,
                        }
                    ),
                    flush=True,
                )
        return observe_pump

    def trace_thread(frame, event, argument):
        if frame.f_code.co_name == "handle" and frame.f_code.co_filename == str(pump_file):
            return observe_pump
        return None

    threading.settrace(trace_thread)
    from potbot.desktop_settings import native_stylesheet
    from potbot.desktop_settings_client import NativeSettingsClient
    from tests.native_remote_app_ui import ApplicationAPI

    class Gateway:
        def __init__(self, *unused):
            pass

        def viewer(self, operation, value):
            return call(operation, value)

    implementation.RemoteApplicationsClient = Gateway
    fixture = ApplicationAPI()
    original = fixture.client()
    api = SimpleNamespace(
        client=NativeSettingsClient(
            replace(original.connection, workspace_id=metadata["workspaceId"]), original.transport
        ),
        principal=metadata["principalId"],
        connection={"nodeId": metadata["nodeId"]},
    )
    app = QApplication.instance() or QApplication([])
    parent = QMainWindow()
    parent.setWindowTitle("Actual Xpra application windows · disposable Linux acceptance")
    label = QLabel(
        "Two real workspace application processes.\n"
        + (
            "Authenticated native Syn stream; one disposable CI kernel."
            if metadata["nativeSyn"]
            else "Synthetic direct route; native Syn transport remains unqualified."
        )
        + "\nPhysical hosts and performance remain unqualified."
    )
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    parent.setCentralWidget(label)
    parent.setStyleSheet(native_stylesheet("dark"))
    parent.resize(1440, 900)
    parent.show()
    viewer = implementation.create_viewer(parent, api, metadata["guiEpoch"])

    def until(predicate, seconds=75):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            assert not viewer.closed, "Actual Xpra viewer closed before acceptance"
            if predicate():
                return
            time.sleep(0.005)
        raise AssertionError("Actual Qt/Xpra decoder exceeded its deadline")

    def js(page, source):
        reply = []
        page.runJavaScript(source, lambda value: reply.append(value))
        until(lambda: bool(reply), 5)
        return reply[0]

    def type_key(dock):
        position = json.loads(
            js(
                dock.view.page(),
                "JSON.stringify((()=>{const r=document.querySelector('canvas').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})())",
            )
        )
        target = dock.view.focusProxy()
        assert target is not None, "Actual Chromium input widget is unavailable"
        target.setFocus()
        QTest.mouseClick(
            target,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            QPoint(int(position[0]), int(position[1])),
        )
        QTest.keyClick(target, Qt.Key.Key_A)
        QTest.qWait(200)

    try:
        until(lambda: len(viewer.docks) == 2)
        docks = {
            "one" if dock.windowTitle().endswith(" one") else "two": dock
            for dock in viewer.docks.values()
        }
        assert len(docks) == 2
        for label, color in (("one", "[24,181,107,255]"), ("two", "[65,105,225,255]")):
            until(
                lambda label=label, color=color: (
                    js(
                        docks[label].view.page(),
                        "JSON.stringify(Array.from(document.querySelector('canvas').getContext('2d').getImageData(100,100,1,1).data))",
                    )
                    == color
                )
            )
        js(
            docks["one"].view.page(),
            "window.nativeKeyEvents=0;window.addEventListener('keydown',()=>window.nativeKeyEvents++)",
        )
        before = call("evidence")["oneKeys"]
        type_key(docks["one"])
        assert js(docks["one"].view.page(), "window.nativeKeyEvents") > 0
        assert call("evidence")["oneKeys"] == before
        viewer.toggle_input()
        until(lambda: viewer.input_enabled)
        until(
            lambda: (
                "Input enabled"
                in (
                    js(docks["one"].view.page(), "document.querySelector('footer').textContent")
                    or ""
                )
            )
        )
        type_key(docks["one"])
        until(lambda: call("evidence")["oneKeys"] == before + "a")
        viewer.toggle_input()
        until(lambda: not viewer.input_enabled)
        until(
            lambda: all(
                "Read only"
                in (js(dock.view.page(), "document.querySelector('footer').textContent") or "")
                for dock in docks.values()
            )
        )
        type_key(docks["one"])
        after_release = call("evidence")["oneKeys"]
        assert after_release == before + "a", (
            "Released input changed the disposable key count: "
            + str(len(after_release))
            + " versus "
            + str(len(before) + 1)
        )
        args.output.mkdir(parents=True, exist_ok=True)
        assert parent.grab().save(str(args.output / "actual-xpra-application-windows.png"))
        receipt = {
            "result": "passed",
            "actual_Qt_HTML5_decode": True,
            "real_Xpra_window_pixels": 2,
            "actual_pointer_keyboard_through_decoder": True,
            "view_only_and_input_release": True,
            "release_visible_read_only": True,
            "native_Syn_stream": metadata["nativeSyn"],
            "physical_hosts": False,
            "performance_qualified": False,
            "routing_authority": (
                "authenticated native Syn stream; synthetic Home profile admission and control grant"
                if metadata["nativeSyn"]
                else "synthetic direct gateway; actual Home leases and target stream manager"
            ),
            "blogworthiness": "FAIL: routine isolated acceptance; feature story retained by implementation owner",
        }
    finally:
        threading.settrace(None)
        viewer.close()
        viewer.open_thread.join(3)
        viewer.server.thread.join(3)
        if viewer.server.detach_thread is not None:
            viewer.server.detach_thread.join(3)
        parent.close()
        for _ in range(100):
            app.processEvents()
            time.sleep(0.005)
    assert not viewer.open_thread.is_alive() and not viewer.server.thread.is_alive()
    receipt["viewer_threads_retired"] = True
    (args.output / "actual-xpra-client.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
