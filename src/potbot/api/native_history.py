"""Read-only native Home sessions and reasoning snapshots."""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from typing import Any

from potbot.api.native_operations import home
from potbot.api.workbench_transport import workbench_request
from potbot.desktop_settings_client import (
    NativeSettingsClient,
    NativeSettingsError,
    _json,
    http_transport,
)
from potbot.domain.operation_workbench import canonical_uuid

Row = dict[str, Any]


def check(ok: bool) -> None:
    if not ok:
        raise NativeSettingsError("invalid_response")


def summary(row: Row) -> Row:
    canonical_uuid(row["id"])
    check(isinstance(row["title"], str) and bool(row["title"].strip()) and len(row["title"]) <= 120)
    check(type(row["revision"]) is int and 0 <= row["revision"] <= 200)
    check(
        isinstance(row["updatedAt"], str)
        and "T" in row["updatedAt"]
        and len(row["updatedAt"]) <= 55
    )
    return {k: row[k] for k in ("id", "title", "revision", "updatedAt")}


def run_id(value: str) -> str:
    check(isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value) is not None)
    return value


def project_graph(data: Row, identity: str) -> Row:
    check(data["run_id"] == run_id(identity))
    snapshot = data["snapshot"]
    nodes = snapshot["nodes"]
    revision = snapshot["revision"]
    check(
        type(revision) is int and revision >= 0 and isinstance(nodes, list) and len(nodes) <= 1500
    )
    by_id: dict[str, Row] = {}
    for node in nodes:
        key = node["id"]
        parent = node["parent_id"]
        check(isinstance(key, str) and 0 < len(key) <= 128 and key not in by_id)
        check(parent is None or isinstance(parent, str) and 0 < len(parent) <= 128)
        check(isinstance(node["hypothesis"], str))
        check(
            node["state"]
            in ("pending", "running", "completed", "rejected", "pruned", "indeterminate")
        )
        by_id[key] = {"parent": parent, "label": node["hypothesis"][:4096], "state": node["state"]}
    # Reject orphan branches and cycles before constructing any Qt objects.
    depths: dict[str, int] = {}
    for key in by_id:
        path: list[str] = []
        cursor: str | None = key
        while cursor is not None and cursor not in depths:
            check(cursor in by_id and cursor not in path and len(path) < 128)
            path.append(cursor)
            cursor = by_id[cursor]["parent"]
        depth = depths[cursor] if cursor is not None else 0
        for item in reversed(path):
            depth += 1
            check(depth <= 128)
            depths[item] = depth
    return {"id": identity, "revision": revision, "nodes": {key: by_id[key] for key in depths}}


class History:
    def __init__(self, client: NativeSettingsClient) -> None:
        self.client = client
        check(client.connection.principal_id is not None)

    def _get(self, path: str) -> Row:
        c = self.client.connection
        # Session responses have no scope envelope. Check the authenticated principal first.
        scope_client = self.client
        if self.client.transport is http_transport:
            scope_client = NativeSettingsClient(c, partial(workbench_request, http_transport))
        scope_client.read("catalogue", c.principal_id)
        headers = {
            "Authorization": "Bearer " + c.token,
            "X-Potbot-Workspace": c.workspace_id,
            "X-Potbot-Expected-Principal": str(c.principal_id),
            "Accept": "application/json",
        }
        limit = 8 * 1024 * 1024
        status, raw = workbench_request(
            self.client.transport, "GET", c.base + path, headers, None, response_limit=limit
        )
        if status != 200:
            raise NativeSettingsError("scope" if status in (401, 403, 404) else "unavailable")
        result: Row = _json(raw, response_limit=limit)
        check(isinstance(result, dict))
        return result

    def sessions(self) -> list[Row]:
        items = self._get("/v1/ui/sessions")["items"]
        check(isinstance(items, list) and len(items) <= 50)
        rows = [summary(item) for item in items]
        check(len({r["id"] for r in rows}) == len(rows))
        return rows

    def read(self, identity: str) -> Row:
        data = self._get("/v1/ui/sessions/" + str(canonical_uuid(identity)))
        session = summary(data["session"])
        turns = data["turns"]
        check(session["id"] == identity and isinstance(turns, list) and len(turns) <= 40)
        previous = 0
        seen = set()
        for turn in turns:
            canonical_uuid(turn["id"])
            check(turn["id"] not in seen)
            seen.add(turn["id"])
            ordinal = turn["ordinal"]
            check(
                type(ordinal) is int
                and 1 <= ordinal <= 200
                and (previous == 0 or ordinal == previous + 1)
            )
            previous = ordinal
            check(
                isinstance(turn["user"], str)
                and bool(turn["user"].strip())
                and len(turn["user"]) <= 16000
            )
            check(turn["state"] in ("pending", "completed", "indeterminate"))
            answer = turn["assistant"]
            if turn["state"] == "completed":
                check(isinstance(answer, str) and len(answer) <= 32000)
            else:
                check(answer is None)
            if turn["runId"] is not None:
                run_id(turn["runId"])
        check(data["moreBefore"] is bool(turns and turns[0]["ordinal"] > 1))
        return {"session": session, "turns": turns, "moreBefore": data["moreBefore"]}

    def graph(self, identity: str) -> Row:
        return project_graph(self._get("/v1/reasoning/" + run_id(identity)), identity)


def create_history_widget(
    parent: Any, loader: Callable[[], History] = lambda: History(home())
) -> Any:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QComboBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QTabWidget,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    class Panel(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.pool = ThreadPoolExecutor(max_workers=1)
            self.destroyed.connect(lambda: self.pool.shutdown(wait=False, cancel_futures=True))
            self.future: Future[Any] | None = None
            self.history: History | None = None
            self.action = ""
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.finish)
            layout = QVBoxLayout(self)
            self.tabs = QTabWidget()
            layout.addWidget(self.tabs)
            chat = QWidget()
            self.tabs.addTab(chat, "Chat history")
            body = QVBoxLayout(chat)
            line = QHBoxLayout()
            body.addLayout(line)
            self.refresh = QPushButton("Load sessions")
            self.refresh.clicked.connect(self.reload_sessions)
            self.sessions = QComboBox()
            self.sessions.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.sessions.currentIndexChanged.connect(self.clear_chat)
            self.open_chat = QPushButton("Open chat")
            self.open_chat.clicked.connect(self.read_chat)
            line.addWidget(self.refresh)
            line.addWidget(self.sessions, 1)
            line.addWidget(self.open_chat)
            self.transcript = QPlainTextEdit()
            self.transcript.setReadOnly(True)
            self.transcript.setPlaceholderText(
                "Load your recent Home conversations. Messages are read-only."
            )
            body.addWidget(self.transcript)
            links = QHBoxLayout()
            body.addLayout(links)
            self.turns = QComboBox()
            self.link = QPushButton("View reasoning")
            self.link.clicked.connect(self.linked)
            links.addWidget(self.turns, 1)
            links.addWidget(self.link)
            graph = QWidget()
            self.tabs.addTab(graph, "Reasoning graph")
            view = QVBoxLayout(graph)
            bar = QHBoxLayout()
            view.addLayout(bar)
            self.identity = QLineEdit()
            self.identity.setPlaceholderText("Reasoning run ID from Home")
            self.graph_button = QPushButton("Load graph")
            self.graph_button.clicked.connect(self.read_graph)
            bar.addWidget(self.identity, 1)
            bar.addWidget(self.graph_button)
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["Reasoning step", "State"])
            self.tree.header().setStretchLastSection(False)
            self.tree.setColumnWidth(0, 380)
            self.tree.setColumnWidth(1, 130)
            self.tree.currentItemChanged.connect(self.details)
            view.addWidget(self.tree, 2)
            self.detail = QPlainTextEdit()
            self.detail.setReadOnly(True)
            view.addWidget(self.detail, 1)
            self.identity.textChanged.connect(self.clear_graph)
            self.notice = QLabel("Load sessions when Home is ready.")
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)
            self.controls()

        def controls(self) -> None:
            free = self.future is None
            self.refresh.setEnabled(free)
            self.sessions.setEnabled(free)
            self.open_chat.setEnabled(free and self.sessions.count() > 0)
            self.link.setEnabled(free and self.turns.count() > 0)
            self.identity.setReadOnly(not free)
            self.graph_button.setEnabled(
                free and re.fullmatch("[0-9a-f]{32}", self.identity.text().strip()) is not None
            )

        def clear_chat(self) -> None:
            self.identity.clear()
            self.transcript.clear()
            self.turns.clear()
            self.controls()

        def clear_graph(self) -> None:
            self.tree.clear()
            self.detail.clear()
            self.controls()

        def request(self, action: str, read: Callable[[History], Any]) -> None:
            if self.future is not None:
                return
            self.action = action
            current = self.history

            def work() -> Any:
                history = current or loader()
                return history, read(history)

            self.notice.setText("Reading from Home...")
            self.future = self.pool.submit(work)
            self.controls()
            self.timer.start(75)

        def reload_sessions(self) -> None:
            self.clear_chat()
            self.sessions.clear()
            self.clear_graph()
            self.history = None
            self.request("sessions", lambda h: h.sessions())

        def read_chat(self) -> None:
            identity = self.sessions.currentData()
            self.clear_chat()
            self.request("chat", lambda h: h.read(identity))

        def linked(self) -> None:
            self.identity.setText(self.turns.currentData())
            self.tabs.setCurrentIndex(1)
            self.read_graph()

        def read_graph(self) -> None:
            identity = self.identity.text().strip()
            self.clear_graph()
            self.request("graph", lambda h: h.graph(identity))

        def details(self, item: Any) -> None:
            self.detail.setPlainText(item.data(0, Qt.ItemDataRole.UserRole) if item else "")

        def finish(self) -> None:
            if self.future is None or not self.future.done():
                return
            self.timer.stop()
            future, self.future = self.future, None
            try:
                self.history, value = future.result()
            except Exception:
                self.notice.setText(
                    "Cannot verify this history. Check your workspace and reconnect to Home."
                )
                self.controls()
                return
            if self.action == "sessions":
                for row in value:
                    self.sessions.addItem(row["title"] + " / " + row["updatedAt"][:16], row["id"])
                self.notice.setText(f"{len(value)} recent sessions. Select a chat to read it.")
            elif self.action == "chat":
                lines = []
                for turn in value["turns"]:
                    answer = (
                        turn["assistant"]
                        if turn["assistant"] is not None
                        else "[" + turn["state"] + "]"
                    )
                    lines.append(
                        f"Turn {turn['ordinal']} / You\n{turn['user']}\n\nPotbot\n{answer}"
                    )
                    if turn["runId"]:
                        self.turns.addItem(
                            f"Turn {turn['ordinal']} / {turn['state']}", turn["runId"]
                        )
                self.transcript.setPlainText("\n\n".join(lines))
                self.notice.setText(
                    "Showing the latest 40 turns."
                    if value["moreBefore"]
                    else f"{len(lines)} saved turns."
                )
            else:
                items: dict[str, Any] = {}
                for key, node in value["nodes"].items():
                    item = QTreeWidgetItem([node["label"][:120], node["state"]])
                    item.setData(0, Qt.ItemDataRole.UserRole, node["label"])
                    if node["parent"] is None:
                        self.tree.addTopLevelItem(item)
                    else:
                        items[node["parent"]].addChild(item)
                    items[key] = item
                self.tree.expandToDepth(2)
                if items:
                    self.tree.setCurrentItem(next(iter(items.values())))
                self.notice.setText(
                    f"Snapshot revision {value['revision']} / {len(items)} nodes. Load graph to refresh."
                )
            self.controls()

    return Panel()
