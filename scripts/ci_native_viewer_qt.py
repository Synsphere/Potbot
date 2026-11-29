"""Actual native Qt/WebEngine window import with synthetic Xpra bitmap events.

This fixture qualifies the native client UI, canonical frame contract and cleanup.
It does not qualify Xpra wire decoding, Syn transport, real application processes,
physical hosts or 60 fps. The client uses Windows QPA (hidden) or Linux XCB.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "windows" if sys.platform == "win32" else "xcb"
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication

    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    from PySide6.QtWebEngineWidgets import QWebEngineView  # noqa: F401 - initialize before app

    from potbot import desktop_remote_viewer as implementation
    from potbot.desktop_remote_applications import create_application_window
    from potbot.desktop_settings import native_stylesheet
    from tests.native_remote_app_ui import ApplicationAPI

    app = QApplication.instance() or QApplication([])
    for candidate in (
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/segoeui.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if candidate.is_file():
            identity = QFontDatabase.addApplicationFont(str(candidate))
            families = QFontDatabase.applicationFontFamilies(identity)
            if families:
                app.setFont(QFont(families[0], 10))
                break
    args.output.mkdir(parents=True, exist_ok=True)
    api = ApplicationAPI()
    now = datetime.now(UTC).isoformat()
    for index, name in enumerate(("Fixture counter", "Fixture editor")):
        recipe = {**api.view["recipes"][0], "name": name, "operationId": str(56 + index) * 32}
        if index == 0:
            api.view["recipes"][0] = recipe
        else:
            api.view["recipes"].append(recipe)
        api.view["sessions"].append(
            {
                "sessionId": str(uuid4()),
                "state": "running",
                "sequence": 1,
                "pid": 4242 + index,
                "operationId": recipe["operationId"],
                "installationSha256": recipe["installationSha256"],
                "environmentSha256": api.view["environmentSha256"],
                "guiEpoch": api.view["guiEpoch"],
                "reason": "original_application_running",
                "createdAt": now,
                "updatedAt": now,
            }
        )
    state = {"sequence": 0, "input": False, "calls": []}
    stream_id = str(uuid4())

    class SyntheticViewAPI:
        def __init__(self, *unused):
            pass

        def viewer(self, operation, value):
            state["calls"].append(operation)
            if operation == "open":
                return {
                    "streamId": stream_id,
                    "guiEpoch": api.view["guiEpoch"],
                    "token": "synthetic-view-ticket",
                    "expiresAt": (datetime.now(UTC) + timedelta(seconds=25)).isoformat(),
                    "connectionId": api.view["connectionId"],
                    "viewOnly": True,
                }
            if operation == "detach":
                return {"streamId": stream_id, "state": "detached", "applicationsStopped": False}
            if operation == "input":
                state["input"] = value["enabled"]
            if operation == "exchange":
                state["sequence"] += 1
            result = {
                "streamId": stream_id,
                "guiEpoch": api.view["guiEpoch"],
                "sequence": state["sequence"],
                "viewOnly": not state["input"],
                "expiresAt": (datetime.now(UTC) + timedelta(seconds=25)).isoformat(),
            }
            if operation == "exchange":
                result.update(data="", more=False)
            return result

    implementation.RemoteApplicationsClient = SyntheticViewAPI
    window = create_application_window(
        None,
        api.client(),
        api.view["principalId"],
        api.connection,
        directory=args.output / "private-journal",
    )
    if sys.platform == "win32":
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.setStyleSheet(native_stylesheet("dark"))
    window.resize(1440, 900)
    window.show()
    viewer = None

    def until(predicate, seconds=12):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        raise AssertionError("Native graphics fixture exceeded its deadline")

    def js(page, script):
        received = []
        page.runJavaScript(script, lambda value: received.append(value))
        until(lambda: bool(received))
        return received[0]

    def inject(script):
        return js(
            viewer.page,
            "document.querySelector('iframe').contentWindow.eval(" + json.dumps(script) + ")",
        )

    def open_window(identity, generation, title):
        value = {
            "type": "potbot:xpra",
            "channel": viewer.server.channel,
            "action": "open",
            "id": identity,
            "generation": generation,
            "title": title,
            "width": 320,
            "height": 180,
            "x": 0,
            "y": 0,
        }
        inject("parent.postMessage(" + json.dumps(value) + ",location.origin)")
        until(lambda: (identity, generation) in viewer.docks)
        dock = viewer.docks[(identity, generation)]
        until(lambda: js(dock.view.page(), "typeof window.potbotNativeVisible") == "function")
        return dock

    def frame(identity, generation, sequence, color, *, full=True):
        size = 320 if full else 20
        height = 180 if full else 20
        value = {
            "type": "potbot:xpra",
            "channel": viewer.server.channel,
            "action": "frame",
            "id": identity,
            "generation": generation,
            "sequence": sequence,
            "full": full,
            "x": 0,
            "y": 0,
            "width": size,
            "height": height,
            "surfaceWidth": 320,
            "surfaceHeight": 180,
        }
        script = (
            "(()=>{const c=document.createElement('canvas');c.width="
            + str(size)
            + ";c.height="
            + str(height)
            + ";const g=c.getContext('2d');g.fillStyle="
            + json.dumps(color)
            + ";g.fillRect(0,0,c.width,c.height);createImageBitmap(c).then(bitmap=>parent.postMessage({..."
            + json.dumps(value)
            + ",bitmap},location.origin,[bitmap]));})()"
        )
        inject(script)

    def pixel(dock, x=0, y=0):
        return js(
            dock.view.page(),
            "JSON.stringify(Array.from(document.querySelector('canvas').getContext('2d').getImageData("
            + str(x)
            + ","
            + str(y)
            + ",1,1).data))",
        )

    try:
        until(lambda: window.job is None)
        assert window.view is not None
        window.attach()
        viewer = window.viewer
        assert viewer is not None
        until(lambda: viewer.page.url().path() == "/native/hub.html")
        until(lambda: js(viewer.page, "typeof window.potbotInput") == "function")
        until(
            lambda: (
                js(viewer.page, "document.querySelector('iframe').contentWindow.location.origin")
                == viewer.server.origin
            )
        )
        until(
            lambda: (
                js(
                    viewer.page,
                    "typeof document.querySelector('iframe').contentWindow.PotbotXpraBridge",
                )
                == "object"
            )
        )
        left = open_window("xwin-1", 1, "Synthetic counter")
        right = open_window("xwin-2", 1, "Synthetic editor")
        frame("xwin-1", 1, 1, "#18b56b")
        frame("xwin-2", 1, 1, "#4169e1")
        until(lambda: pixel(left) == "[24,181,107,255]" and pixel(right) == "[65,105,225,255]")
        frame("xwin-1", 1, 2, "#eebc32", full=False)
        until(lambda: pixel(left) == "[238,188,50,255]")
        assert pixel(left, 100, 100) == "[24,181,107,255]"
        frame("xwin-1", 1, 4, "#ff0000", full=False)
        for _ in range(30):
            app.processEvents()
            time.sleep(0.005)
        assert pixel(left) == "[238,188,50,255]"
        frame("xwin-1", 1, 5, "#18b56b")
        until(lambda: pixel(left) == "[24,181,107,255]")
        window.input()
        until(lambda: viewer.input_enabled)
        window.input()
        until(lambda: not viewer.input_enabled)
        left.close()
        assert not left.isVisible() and not viewer.closed
        viewer.show_windows()
        assert left.isVisible()
        for _ in range(100):
            app.processEvents()
            time.sleep(0.005)
        assert pixel(left) == "[24,181,107,255]" and pixel(right) == "[65,105,225,255]"
        assert window.grab().save(str(args.output / "native-application-windows-fixture.png"))
        assert not any(call[1] == "application-commands" for call in api.calls)
        receipt = {
            "result": "passed",
            "qualification": "actual_native_Qt_WebEngine_synthetic_Xpra_events",
            "qt_platform": os.environ["QT_QPA_PLATFORM"],
            "native_docks": len(viewer.docks),
            "full_damage_gap_resync_verified": True,
            "detach_restore_verified": True,
            "input_control_ui_verified": True,
            "real_Xpra_wire": False,
            "native_Syn_stream": False,
            "physical_host": False,
            "performance_qualified": False,
        }
    finally:
        window.close()
        if viewer is not None:
            viewer.close()
            viewer.server.thread.join(3)
            viewer.open_thread.join(3)
            if viewer.server.detach_thread is not None:
                viewer.server.detach_thread.join(3)
        for _ in range(100):
            app.processEvents()
            time.sleep(0.005)
    assert not viewer.server.thread.is_alive() and not viewer.open_thread.is_alive()
    assert state["calls"].count("detach") == 1
    receipt["viewer_threads_retired"] = True
    receipt["blogworthiness"] = (
        "FAIL: routine synthetic UI regression; feature story retained by the implementation task"
    )
    (args.output / "native-viewer.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
