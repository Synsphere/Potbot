"""Native controls for the existing loopback Home application proxy."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from potbot.api.workbench_transport import workbench_request
from potbot.desktop_settings_client import Transport, _json, http_transport
from potbot.desktop_state import WEB_UI_URL
from potbot.domain.operation_workbench import canonical_uuid


class ApplicationError(Exception):
    """Display only static messages, never upstream exception text."""


def require(valid: bool) -> None:
    if not valid:
        raise ApplicationError("Home returned an invalid application record. Refresh the list.")


@dataclass(frozen=True)
class Choice:
    kind: str
    title: str


@dataclass(frozen=True)
class Session:
    id: str
    app: Choice
    state: str
    detached: bool
    started: int
    exit_code: int | None


@dataclass(frozen=True)
class Inventory:
    workspace: str
    configured: bool
    readonly: bool
    choices: tuple[Choice, ...]
    sessions: tuple[Session, ...]


def choice(row: Any) -> Choice:
    require(isinstance(row, dict))
    kind, title = row.get("kind"), row.get("title")
    require(isinstance(kind, str) and re.fullmatch("[a-z][a-z0-9-]{1,31}", kind) is not None)
    require(
        isinstance(title, str) and bool(title.strip()) and len(title) <= 80 and title.isprintable()
    )
    return Choice(kind, title)


def session(row: Any) -> Session:
    app = choice(row)
    identity, state = row.get("id"), row.get("state")
    detached, started, code = row.get("detached"), row.get("startedAt"), row.get("exitCode")
    require(isinstance(identity, str) and re.fullmatch("[0-9a-f]{32}", identity) is not None)
    require(state in ("running", "indeterminate", "exited") and type(detached) is bool)
    require(type(started) is int and 0 <= started < 2**53)
    require("exitCode" in row and (code is None or (type(code) is int and -255 <= code <= 255)))
    return Session(identity, app, state, detached, started, code)


def local_workspace() -> str:
    from potbot.service import ServiceConfig, config_path

    return ServiceConfig.load(config_path()).workspace_id


class Applications:
    def __init__(
        self, workspace: Callable[[], str] = local_workspace, transport: Transport = http_transport
    ) -> None:
        self.workspace = workspace
        self.transport = transport

    def _request(
        self,
        workspace: str,
        tail: str = "",
        body: bytes | None = None,
        *,
        browser_start: bool = False,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "X-Potbot-Workspace": str(canonical_uuid(workspace)),
        }
        if body is not None:
            headers.update({"Origin": WEB_UI_URL, "Content-Type": "application/json"})
        status, raw = workbench_request(
            self.transport,
            "GET" if body is None else "POST",
            WEB_UI_URL + "/api/ui/xpra/apps" + tail,
            headers,
            body,
            response_limit=45000,
            mutation_timeout=175 if browser_start else 60,
        )
        if status in (400, 403, 404, 409):
            raise ApplicationError(
                "Home rejected the request. Refresh and check the workspace and session."
            )
        require(status == (201 if body is not None and not tail else 200))
        data: dict[str, Any] = _json(raw, response_limit=45000)
        require(
            isinstance(data, dict)
            and data.get("workspaceId") == workspace
            and self.workspace() == workspace
        )
        return data

    def inventory(self) -> Inventory:
        workspace = self.workspace()
        data = self._request(workspace)
        configured, readonly = data.get("configured"), data.get("xpraReadOnly", False)
        require(type(configured) is bool and type(readonly) is bool)
        require(isinstance(data.get("choices"), list) and len(data["choices"]) <= 12)
        require(isinstance(data.get("sessions"), list) and len(data["sessions"]) <= 100)
        choices = tuple(choice(row) for row in data["choices"])
        sessions = tuple(session(row) for row in data["sessions"])
        require(
            len({a.kind for a in choices}) == len(choices)
            and len({s.id for s in sessions}) == len(sessions)
        )
        require(configured or not (choices or sessions))
        return Inventory(workspace, configured is True, readonly, choices, sessions)

    def command(
        self, observed: Inventory, action: str, target: Choice | Session, *, confirmed: bool
    ) -> Session:
        # xpraReadOnly governs keyboard and pointer input. The operator proxy
        # separately admits named recipes and session lifecycle commands.
        require(confirmed is True and observed.configured)
        require(self.workspace() == observed.workspace)
        # Revalidate the selected record after the operator has reviewed it.
        current = self.inventory()
        require(
            current.workspace == observed.workspace
            and current.configured
            and current.readonly == observed.readonly
        )
        if isinstance(target, Choice):
            require(action == "start" and target in observed.choices and target in current.choices)
            data = self._request(
                current.workspace,
                body=json.dumps({"kind": target.kind}).encode(),
                browser_start=target.kind == "controlled-browser",
            )
            result = session(data.get("session"))
            require(result.app == target and all(item.id != result.id for item in current.sessions))
        else:
            require(
                target in observed.sessions
                and target in current.sessions
                and target.state == "running"
            )
            require(action == "terminate" or action == ("attach" if target.detached else "detach"))
            data = self._request(current.workspace, "/" + target.id + "/" + action, b"")
            result = session(data.get("session"))
            require(
                (result.id, result.app, result.started) == (target.id, target.app, target.started)
            )
            if action != "terminate":
                require(result.detached == (action == "detach"))
        return result


def create_applications_widget(
    parent: Any, *, empty_message: str, client: Applications | None = None
) -> Any:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QComboBox,
        QHBoxLayout,
        QLabel,
        QMessageBox,
        QPushButton,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    service = client or Applications()

    class Panel(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.pool = ThreadPoolExecutor(max_workers=1)
            self.destroyed.connect(lambda: self.pool.shutdown(wait=False, cancel_futures=True))
            self.future: Future[Any] | None = None
            self.snapshot: Inventory | None = None
            self.online = False
            self.generation = 0
            self.request_generation = 0
            self.action = ""
            self.warning = ""
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.finish)
            self.poll = QTimer(self)
            self.poll.timeout.connect(self.auto_refresh)
            self.poll.start(30000)
            layout = QVBoxLayout(self)
            controls = QHBoxLayout()
            layout.addLayout(controls)
            self.refresh = QPushButton("Refresh apps")
            self.refresh.clicked.connect(self.load)
            self.choices = QComboBox()
            self.choices.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.start = QPushButton("Launch")
            self.start.clicked.connect(lambda: self.confirm("start"))
            controls.addWidget(self.refresh)
            controls.addWidget(self.choices, 1)
            controls.addWidget(self.start)
            self.rows = QTreeWidget()
            self.rows.setHeaderLabels(["Application", "State", "Connection", "Exit", "Session ID"])
            self.rows.setRootIsDecorated(False)
            self.rows.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.rows.setColumnWidth(0, 180)
            self.rows.setColumnWidth(1, 135)
            self.rows.setColumnWidth(2, 120)
            self.rows.setColumnWidth(3, 50)
            self.rows.setMinimumHeight(74)
            self.rows.currentItemChanged.connect(self.controls)
            layout.addWidget(self.rows)
            line = QHBoxLayout()
            self.message = QLabel("Waiting for Home and Xpra.")
            self.message.setTextFormat(Qt.TextFormat.PlainText)
            self.message.setWordWrap(True)
            line.addWidget(self.message, 1)
            self.toggle = QPushButton("Detach")
            self.toggle.clicked.connect(self.connection_action)
            self.stop = QPushButton("Terminate")
            self.stop.clicked.connect(lambda: self.confirm("terminate"))
            line.addWidget(self.toggle)
            line.addWidget(self.stop)
            layout.addLayout(line)
            stream = QHBoxLayout()
            self.windows = QPushButton("Show live windows")
            self.windows.clicked.connect(self.show_windows)
            self.disconnect_view = QPushButton("Disconnect view")
            self.disconnect_view.clicked.connect(lambda: self.end_view())
            self.stream_status = QLabel("View only · workspace windows")
            self.stream_status.setWordWrap(True)
            stream.addWidget(self.windows)
            stream.addWidget(self.stream_status, 1)
            stream.addWidget(self.disconnect_view)
            layout.addLayout(stream)
            self.viewer: Any = None
            self.view_workspace = ""
            self.view_timer = QTimer(self)
            self.view_timer.timeout.connect(self.update_view)
            self.controls()

        def show_windows(self) -> None:
            if not self.online or not self.snapshot or not self.snapshot.configured:
                return
            if self.viewer is not None and self.viewer.closed:
                self.end_view()
            if self.viewer is not None:
                self.viewer.show_windows()
                return
            try:
                from potbot.api.home_viewer import open_home

                self.view_workspace = self.snapshot.workspace
                self.viewer = open_home(parent, service, self.view_workspace)
            except Exception:
                self.end_view("Live windows unavailable. Check Qt WebEngine and Home.")
                return
            self.connect_deadline = time.monotonic() + 120
            self.view_timer.start(500)
            self.update_view()
            self.controls()

        def update_view(self) -> None:
            viewer = self.viewer
            if viewer is None:
                return
            if viewer.closed:
                self.end_view("Stream disconnected. Reconnect to show windows.")
            elif viewer.server.connected.is_set():
                count = len(viewer.docks)
                self.stream_status.setText(
                    f"View only · {count} live window" + ("" if count == 1 else "s")
                )
            elif time.monotonic() >= self.connect_deadline:
                self.end_view("Connection timed out. Show live windows to retry.")
            else:
                self.stream_status.setText("Connecting to Home…")

        def end_view(self, message: str = "View only · workspace windows") -> None:
            self.view_timer.stop()
            viewer, self.viewer = self.viewer, None
            if viewer is not None:
                viewer.close()
            self.stream_status.setText(message)
            self.controls()

        def selected(self) -> Session | None:
            row = self.rows.currentItem()
            if row is None or self.snapshot is None:
                return None
            return next((s for s in self.snapshot.sessions if s.id == row.text(4)), None)

        def controls(self) -> None:
            idle = self.online and self.future is None
            writable = bool(idle and self.snapshot and self.snapshot.configured)
            self.windows.setEnabled(writable)
            self.disconnect_view.setEnabled(self.viewer is not None)
            self.refresh.setEnabled(idle)
            self.choices.setEnabled(writable)
            self.start.setEnabled(writable and self.choices.currentIndex() >= 0)
            selected = self.selected()
            active = bool(writable and selected and selected.state == "running")
            self.toggle.setText("Attach" if selected and selected.detached else "Detach")
            self.toggle.setEnabled(active)
            self.stop.setEnabled(active)

        def clear(self) -> None:
            self.snapshot = None
            self.rows.clear()
            self.choices.clear()
            self.controls()

        def readiness(self, web: bool, xpra: bool, detail: str = "") -> None:
            online = web and xpra
            if online != self.online:
                self.generation += 1
                self.online = online
                if not online:
                    self.end_view()
                self.clear()
                if online:
                    self.load()
            if not online:
                self.message.setText(
                    detail or ("Waiting for Xpra." if web else "Waiting for the Home web service.")
                )

        def auto_refresh(self) -> None:
            if self.isVisible() and self.online and not self.warning:
                self.load()

        def load(self) -> None:
            if self.online and self.future is None:
                self.submit("list", service.inventory)

        def submit(self, action: str, call: Callable[[], Any]) -> None:
            self.request_generation = self.generation
            self.action = action
            self.future = self.pool.submit(call)
            self.message.setText(
                "Reading applications..." if action == "list" else "Waiting for Home..."
            )
            self.controls()
            self.timer.start(100)

        def connection_action(self) -> None:
            selected = self.selected()
            if selected:
                self.confirm("attach" if selected.detached else "detach")

        def confirm(self, action: str) -> None:
            snapshot = self.snapshot
            if not self.online or not snapshot or self.future is not None:
                return
            target: Choice | Session | None = self.selected()
            if action == "start":
                index = self.choices.currentIndex()
                if index < 0:
                    return
                target = snapshot.choices[index]
            if target is None:
                return
            label = (
                target.title + " (" + target.kind + ")"
                if isinstance(target, Choice)
                else target.app.title + " / " + target.id
            )
            text = action.capitalize() + " " + label + "?"
            if action == "terminate":
                text += "\nUnsaved work in this application may be lost."
            self.poll.stop()
            try:
                box = QMessageBox(self)
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setWindowTitle("Workspace applications")
                box.setText(text)
                box.setStandardButtons(
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                box.setDefaultButton(QMessageBox.StandardButton.No)
                if box.exec() != QMessageBox.StandardButton.Yes:
                    return
                if self.snapshot is snapshot and self.online and self.future is None:
                    self.submit(
                        action, lambda: service.command(snapshot, action, target, confirmed=True)
                    )
            finally:
                self.poll.start()

        def finish(self) -> None:
            if self.future is None or not self.future.done():
                return
            self.timer.stop()
            future, self.future = self.future, None
            mutation = self.action != "list"
            if self.generation != self.request_generation:
                if mutation:
                    self.warning = "Connection changed. Check the list before repeating a command."
                self.load()
                return
            try:
                result = future.result()
            except Exception:
                self.clear()
                if mutation:
                    self.warning = (
                        "Command unconfirmed. Refresh and verify the session before trying again."
                    )
                self.message.setText(
                    self.warning or "Application list unavailable. Refresh to reconnect."
                )
                return
            if mutation:
                self.warning = f"{result.app.title} / {result.state} / {result.id}"
                self.clear()
                self.load()
                return
            self.display(result)

        def display(self, inventory: Inventory) -> None:
            if self.viewer and (
                self.view_workspace != inventory.workspace or not inventory.configured
            ):
                self.end_view()
            previous = self.selected()
            kind = self.choices.currentData()
            self.clear()
            self.snapshot = inventory
            for app in inventory.choices:
                self.choices.addItem(app.title, app.kind)
            if self.choices.findData(kind) >= 0:
                self.choices.setCurrentIndex(self.choices.findData(kind))
            for s in reversed(inventory.sessions):
                item = QTreeWidgetItem(
                    [
                        s.app.title,
                        s.state,
                        ("Detached" if s.detached else "Attached") if s.state == "running" else "-",
                        str(s.exit_code) if s.exit_code is not None else "-",
                        s.id,
                    ]
                )
                self.rows.addTopLevelItem(item)
                if previous and previous.id == s.id:
                    self.rows.setCurrentItem(item)
            count = sum(s.state == "running" for s in inventory.sessions)
            message = (
                f"{count} running / {len(inventory.sessions)} listed"
                if inventory.sessions
                else empty_message
            )
            if not inventory.configured:
                message = "Home has no application launcher configured."
            elif inventory.readonly:
                message = "Display input is read-only. " + message
            if any(s.state == "indeterminate" for s in inventory.sessions):
                message += (
                    "\nSession outcome unconfirmed. Check the operator audit before relaunching."
                )
            self.message.setText((self.warning + "\n" if self.warning else "") + message)
            self.warning = ""
            self.controls()

    return Panel()
