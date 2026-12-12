"""Regression coverage for read-only Qt history and slow Home calls."""

import json
import time
from uuid import uuid4

import pytest

from potbot.api import workbench_transport as transport
from potbot.api.native_history import History, create_history_widget, project_graph
from potbot.desktop_settings_client import (
    NativeConnection,
    NativeSettingsClient,
    NativeSettingsError,
)

RUN = "b" * 32
SESSION = str(uuid4())
PRINCIPAL = str(uuid4())
SUMMARY = {
    "id": SESSION,
    "title": "Catalogue analysis",
    "revision": 2,
    "updatedAt": "2026-12-12T13:00:00Z",
}


def graph():
    return {
        "run_id": RUN,
        "snapshot": {
            "revision": 4,
            "nodes": [
                {
                    "id": "facts",
                    "parent_id": "root",
                    "state": "completed",
                    "hypothesis": "Count the catalogue entries",
                    "claim_token": "hidden",
                },
                {
                    "id": "root",
                    "parent_id": None,
                    "state": "completed",
                    "hypothesis": "Review the local catalogue",
                },
                {
                    "id": "review",
                    "parent_id": "root",
                    "state": "indeterminate",
                    "hypothesis": "Check for duplicate names",
                },
            ],
        },
    }


def conversation():
    return {
        "session": SUMMARY,
        "moreBefore": False,
        "turns": [
            {
                "id": str(uuid4()),
                "ordinal": 1,
                "state": "completed",
                "user": "Count the entries",
                "assistant": "Four entries.",
                "runId": RUN,
            },
            {
                "id": str(uuid4()),
                "ordinal": 2,
                "state": "indeterminate",
                "user": "Check again",
                "assistant": None,
                "runId": None,
            },
        ],
    }


def fixture_history(monkeypatch, replies):
    def send(method, url, headers, body):
        assert method == "GET" and body is None
        assert headers["X-Potbot-Expected-Principal"] == PRINCIPAL
        assert "X-Potbot-Setup-Token" not in headers
        path, doc = replies.pop(0)
        assert url.endswith(path)
        return 200, json.dumps(doc).encode()

    client = NativeSettingsClient(
        NativeConnection(
            str(uuid4()), "Home", "http://127.0.0.1:8765", "a" * 64, principal_id=PRINCIPAL
        ),
        send,
    )

    def scope(resource, principal):
        assert resource == "catalogue" and principal == PRINCIPAL

    monkeypatch.setattr(client, "read", scope)
    return History(client)


@pytest.mark.parametrize("fault", ["cycle", "duplicate", "orphan", "wrong_run"])
def test_bad_graph_rejected(fault):
    data = graph()
    nodes = data["snapshot"]["nodes"]
    if fault == "cycle":
        nodes[1]["parent_id"] = "facts"
    elif fault == "duplicate":
        nodes.append(nodes[0])
    elif fault == "orphan":
        nodes[0]["parent_id"] = "unknown"
    else:
        data["run_id"] = "d" * 32
    with pytest.raises(NativeSettingsError):
        project_graph(data, RUN)


def test_graph_orders_parents_and_omits_private_fields():
    data = project_graph(graph(), RUN)
    assert list(data["nodes"]) == ["root", "facts", "review"]
    assert "hidden" not in str(data)


@pytest.mark.parametrize("fault", ["wrong_session", "gap", "answer", "duplicate", "invalid_run"])
def test_history_never_mixes_sessions_or_invents_completed_turns(monkeypatch, fault):
    data = conversation()
    first, last = data["turns"]
    if fault == "wrong_session":
        data["session"] = {**SUMMARY, "id": str(uuid4())}
    elif fault == "gap":
        last["ordinal"] = 3
    elif fault == "answer":
        last["assistant"] = "guessed"
    elif fault == "duplicate":
        last["id"] = first["id"]
    else:
        first["runId"] = "../other"
    history = fixture_history(monkeypatch, [(SESSION, data)])
    with pytest.raises(NativeSettingsError):
        history.read(SESSION)


@pytest.mark.parametrize("failure", [503, 502, 504, "unavailable", "invalid_response", 403])
def test_bounded_recovery_never_replays_mutations(monkeypatch, failure):
    calls = []

    def slow(method, url, headers, body, *, response_limit, timeout):
        calls.append((method, timeout, response_limit))
        if isinstance(failure, str):
            raise NativeSettingsError(failure)
        return failure, b""

    monkeypatch.setattr(transport, "http_transport", slow)
    for method in ("GET", "POST"):
        try:
            transport.workbench_request(
                slow,
                method,
                "http://127.0.0.1",
                {},
                None if method == "GET" else b"{}",
                response_limit=91,
            )
        except NativeSettingsError as exc:
            assert exc.code == failure
    expected = [("GET", 20, 91)]
    if failure not in (403, "invalid_response"):
        expected.append(("GET", 40, 91))
    assert calls == expected + [("POST", 60, 91)]


def test_qt_opens_linked_graph_and_clears_on_bad_refresh(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PySide6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    replies = [
        ("/sessions", {"items": [SUMMARY]}),
        (SESSION, conversation()),
        (RUN, graph()),
        (RUN, {**graph(), "run_id": "a" * 32}),
    ]
    history = fixture_history(monkeypatch, replies)
    panel = create_history_widget(None, lambda: history)

    def click(button):
        assert button.isEnabled()
        button.click()
        end = time.monotonic() + 5
        while panel.timer.isActive() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert not panel.timer.isActive()

    try:
        click(panel.refresh)
        click(panel.open_chat)
        assert "[indeterminate]" in panel.transcript.toPlainText()
        click(panel.link)
        assert panel.tabs.currentIndex() == 1
        assert panel.tree.topLevelItem(0).childCount() == 2
        assert panel.detail.toPlainText() == "Review the local catalogue"
        click(panel.graph_button)
        assert panel.tree.topLevelItemCount() == 0 and not panel.detail.toPlainText()
        assert "Cannot verify" in panel.notice.text()
        assert not replies
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
