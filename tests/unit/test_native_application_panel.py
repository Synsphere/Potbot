"""Application panel contract, command safety and startup regression tests."""

import json
import os
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.api.native_applications import (
    ApplicationError,
    Applications,
    create_applications_widget,
)
from potbot.desktop_state import WEB_UI_URL

WORK = str(uuid4())
APP = {"kind": "text-editor", "title": "Text editor"}
SESSION = {
    **APP,
    "id": "1" * 32,
    "startedAt": 120,
    "state": "running",
    "exitCode": None,
    "detached": False,
}
LIST = {
    "workspaceId": WORK,
    "configured": True,
    "xpraReadOnly": False,
    "choices": [APP],
    "sessions": [],
}
BUSY = {**LIST, "sessions": [SESSION]}


class Relay:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.workspace = WORK
        self.client = Applications(lambda: self.workspace, self.send)

    def send(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        assert headers["X-Potbot-Workspace"] == WORK
        assert "Authorization" not in headers and "X-Potbot-Setup-Token" not in headers
        assert url.startswith(WEB_UI_URL + "/api/ui/xpra/apps")
        if method == "POST":
            assert headers["Origin"] == WEB_UI_URL
        response = self.replies.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, int):
            return response, b"private error"
        return (201 if body else 200), json.dumps(response).encode()


@pytest.mark.parametrize(
    "invalid",
    [
        {"workspaceId": str(uuid4())},
        {"choices": [APP, APP]},
        {"choices": [{**APP, "kind": "../command"}]},
        {"configured": False},
        {"xpraReadOnly": 1},
        {"sessions": [SESSION, SESSION]},
        {"sessions": [{**SESSION, "startedAt": True}]},
        {"sessions": [{**SESSION, "exitCode": 256}]},
        {"sessions": [{**SESSION, "id": "../wrong"}]},
        {"sessions": [{**SESSION, "state": "unknown"}]},
    ],
)
def test_rejects_malformed_or_foreign_inventory(invalid):
    with pytest.raises(ApplicationError):
        Relay({**LIST, **invalid}).client.inventory()


def test_confirmation_and_fresh_choice_required():
    relay = Relay(LIST, {**LIST, "choices": []})
    old = relay.client.inventory()
    for consent in (False, True):
        with pytest.raises(ApplicationError):
            relay.client.command(old, "start", old.choices[0], confirmed=consent)
    assert [call[0] for call in relay.calls] == ["GET", "GET"]
    relay.workspace = str(uuid4())
    with pytest.raises(ApplicationError):
        relay.client.command(old, "start", old.choices[0], confirmed=True)
    assert len(relay.calls) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"xpraReadOnly": True},
        {"sessions": []},
        {"sessions": [{**SESSION, "startedAt": 200}]},
        {"sessions": [{**SESSION, "state": "exited"}]},
    ],
)
def test_late_change_prevents_mutation(change):
    relay = Relay(BUSY, {**BUSY, **change})
    old = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.command(old, "terminate", old.sessions[0], confirmed=True)
    assert not any(call[0] == "POST" for call in relay.calls)


@pytest.mark.parametrize("action", ["attach", "detach", "terminate"])
def test_exact_controls(action):
    before = {**BUSY, "sessions": [{**SESSION, "detached": action == "attach"}]}
    result = {
        **SESSION,
        "detached": action == "detach",
        "state": "exited" if action == "terminate" else "running",
    }
    relay = Relay(before, before, {"workspaceId": WORK, "session": result})
    old = relay.client.inventory()
    updated = relay.client.command(old, action, old.sessions[0], confirmed=True)
    assert updated.state == result["state"] and updated.detached == result["detached"]
    assert relay.calls[-1][1].endswith("/" + SESSION["id"] + "/" + action)
    assert relay.calls[-1][3] == b""


def test_operator_can_launch_approved_recipe_on_input_fenced_display():
    readonly = {**LIST, "xpraReadOnly": True}
    relay = Relay(readonly, readonly, {"workspaceId": WORK, "session": SESSION})
    before = relay.client.inventory()
    result = relay.client.command(before, "start", before.choices[0], confirmed=True)
    assert result.id == SESSION["id"]
    assert json.loads(relay.calls[-1][3]) == {"kind": "text-editor"}


def test_launch_rejects_mismatched_session():
    relay = Relay(LIST, LIST, {"workspaceId": WORK, "session": {**SESSION, "kind": "other"}})
    old = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.command(old, "start", old.choices[0], confirmed=True)
    assert json.loads(relay.calls[-1][3]) == {"kind": APP["kind"]}


def test_qt_uncertain_launch_requires_inspection(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PySide6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    relay = Relay(LIST, LIST, TimeoutError("private error"), BUSY, {**BUSY, "xpraReadOnly": True})
    panel = create_applications_widget(None, empty_message="Empty", client=relay.client)

    def wait():
        deadline = time.monotonic() + 6
        while panel.timer.isActive() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert not panel.timer.isActive()

    try:
        panel.readiness(True, True)
        wait()
        assert panel.message.text() == "Empty"
        monkeypatch.setattr(qt.QMessageBox, "exec", lambda self: qt.QMessageBox.StandardButton.No)
        panel.start.click()
        assert len(relay.calls) == 1
        monkeypatch.setattr(qt.QMessageBox, "exec", lambda self: qt.QMessageBox.StandardButton.Yes)
        panel.start.click()
        wait()
        assert not panel.start.isEnabled() and "unconfirmed" in panel.message.text()
        assert "private" not in panel.message.text()
        panel.refresh.click()
        wait()
        assert panel.rows.topLevelItemCount() == 1
        panel.rows.setCurrentItem(panel.rows.topLevelItem(0))
        assert panel.stop.isEnabled()
        panel.refresh.click()
        wait()
        assert panel.stop.isEnabled() and panel.start.isEnabled()
        assert "Display input is read-only" in panel.message.text()
        relay.replies.append(
            {**LIST, "sessions": [{**SESSION, "state": "indeterminate", "exitCode": -15}]}
        )
        panel.refresh.click()
        wait()
        assert "Session outcome unconfirmed" in panel.message.text()
        assert panel.rows.topLevelItem(0).text(3) == "-15"
        assert not panel.stop.isEnabled() and not panel.toggle.isEnabled()
        panel.readiness(False, False)
        assert panel.rows.topLevelItemCount() == 0
        assert sum(call[0] == "POST" for call in relay.calls) == 1
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


@pytest.mark.skipif(os.name != "posix", reason="Linux WSL runtime")
def test_slow_secret_service_keeps_one_child(monkeypatch, tmp_path):
    from potbot import wsl_core_runtime as runtime

    probes = []
    now = [0.0]
    child = SimpleNamespace(poll=lambda: None)
    stopped = threading.Event()

    def wait(seconds):
        now[0] += seconds

    def probe(*args, **kwargs):
        probes.append(1)
        if len(probes) in (1, 2, 54):
            raise runtime.subprocess.TimeoutExpired("busctl", 2)
        return SimpleNamespace(returncode=int(len(probes) <= 55))

    monkeypatch.setattr(stopped, "wait", wait)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(runtime, "_secret_service_command", lambda source: ["fixture"])
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda *a, **k: child)
    monkeypatch.setattr(runtime.subprocess, "run", probe)
    assert runtime._start_secret_service(tmp_path, {}, stopped) is child
    assert len(probes) == 56 and now[0] < 90


@pytest.mark.parametrize("kind, expected", [("text-editor", 60), ("controlled-browser", 175)])
def test_only_browser_start_gets_extended_mutation_budget(monkeypatch, kind, expected):
    from potbot.api import native_applications as module
    from potbot.api import workbench_transport as transport

    app = {"kind": kind, "title": "Test application"}
    inventory = {**LIST, "choices": [app]}
    result = {"workspaceId": WORK, "session": {**SESSION, **app}}
    calls = []

    def send(method, url, headers, body, *, response_limit, timeout):
        calls.append((method, timeout))
        return (
            (200, json.dumps(inventory).encode())
            if method == "GET"
            else (201, json.dumps(result).encode())
        )

    monkeypatch.setattr(transport, "http_transport", send)
    client = module.Applications(lambda: WORK, send)
    observed = client.inventory()
    assert client.command(observed, "start", observed.choices[0], confirmed=True).app.kind == kind
    assert calls == [("GET", 20), ("GET", 20), ("POST", expected)]
