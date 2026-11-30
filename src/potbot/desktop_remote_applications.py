"""Native application manager: retained reviews, separate view/input/stop actions."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.desktop_provisioning_state import ProvisioningJournal
from potbot.desktop_remote_applications_client import RemoteApplicationsClient
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError, _uuid
from potbot.domain.remote_applications import review


class ApplicationJournal(ProvisioningJournal):
    maximum = 4096

    @staticmethod
    def validate(value: Any) -> dict[str, Any]:
        return review(value)

    @staticmethod
    def scope(value: dict[str, Any], workspace: str, principal: str) -> bool:
        _uuid(workspace)
        _uuid(principal)
        review(value)
        return True


def create_application_window(
    parent: Any,
    client: NativeSettingsClient,
    principal: str,
    connection: dict[str, Any],
    *,
    directory: Path,
) -> Any:
    from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QMainWindow,
        QPushButton,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    class Completion(QObject):  # type: ignore[misc, unused-ignore]
        done = Signal(object)

    class Task(QRunnable):  # type: ignore[misc, unused-ignore]
        def __init__(self, work: Any) -> None:
            super().__init__()
            self.work, self.completion = work, Completion()

        def run(self) -> None:
            result: tuple[Any, str | None]
            try:
                result = self.work(), None
            except NativeSettingsError as error:
                result = None, error.code
            except Exception:
                result = None, "unavailable"
            self.completion.done.emit(result)

    class ApplicationsWindow(QMainWindow):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.setWindowFlag(Qt.WindowType.Window, True)
            self.setObjectName("nativeRemoteApplications")
            self.setWindowTitle("Applications · node " + connection["nodeId"][:8])
            self.resize(1120, 760)
            self.api = RemoteApplicationsClient(client, principal, connection)
            self.journal = ApplicationJournal(directory)
            self.view: dict[str, Any] | None = None
            self.pending: dict[str, Any] | None = None
            self.viewer: Any = None
            self.job: Any = None
            self.invalidated = False
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            widget = QWidget()
            layout = QVBoxLayout(widget)
            self.notice = QLabel(
                "Native applications · workspace "
                + client.connection.workspace_id
                + " · node "
                + connection["nodeId"]
            )
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)
            self.recipes = QComboBox()
            self.recipes.setAccessibleName("Installed native application recipes")
            layout.addWidget(self.recipes)
            self.sessions = QTreeWidget()
            self.sessions.setObjectName("nativeApplicationSessions")
            self.sessions.setHeaderLabels(["Application", "State", "Session", "PID"])
            self.sessions.setRootIsDecorated(False)
            self.sessions.header().setStretchLastSection(False)
            self.sessions.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for column in (1, 2, 3):
                self.sessions.header().setSectionResizeMode(
                    column, QHeaderView.ResizeMode.ResizeToContents
                )
            self.sessions.itemSelectionChanged.connect(self.controls)
            layout.addWidget(self.sessions, 1)
            self.confirm = QCheckBox("Approve the selected application launch or Stop")
            self.confirm.toggled.connect(self.controls)
            layout.addWidget(self.confirm)
            actions = QHBoxLayout()
            self.refresh_button = QPushButton("Refresh applications")
            self.refresh_button.clicked.connect(self.refresh)
            self.launch_button = QPushButton("Launch application")
            self.launch_button.setObjectName("nativeApplicationLaunch")
            self.launch_button.clicked.connect(lambda: self.command("launch"))
            self.stop_button = QPushButton("Stop selected application")
            self.stop_button.setObjectName("nativeApplicationStop")
            self.stop_button.clicked.connect(lambda: self.command("stop"))
            self.recover_button = QPushButton("Inspect original command")
            self.recover_button.clicked.connect(self.recover)
            self.retry_button = QPushButton("Resubmit original command")
            self.retry_button.clicked.connect(self.resubmit)
            for button in (
                self.refresh_button,
                self.launch_button,
                self.stop_button,
                self.recover_button,
                self.retry_button,
            ):
                actions.addWidget(button)
            layout.addLayout(actions)
            views = QHBoxLayout()
            self.attach_button = QPushButton("View application windows")
            self.attach_button.setObjectName("nativeApplicationView")
            self.attach_button.clicked.connect(self.attach)
            self.input_button = QPushButton("Enable input")
            self.input_button.clicked.connect(self.input)
            self.detach_button = QPushButton("Detach viewer")
            self.detach_button.clicked.connect(self.detach)
            for button in (self.attach_button, self.input_button, self.detach_button):
                views.addWidget(button)
            layout.addLayout(views)
            self.status = QLabel(
                "Refresh to inspect the current native display. Detach leaves applications running."
            )
            self.status.setTextFormat(Qt.TextFormat.PlainText)
            self.status.setWordWrap(True)
            layout.addWidget(self.status)
            self.setCentralWidget(widget)
            self.controls()
            self.refresh()

        def start(self, kind: str, work: Any) -> None:
            if self.job is not None or self.invalidated:
                return
            self.kind = kind
            self.job = Task(work)
            self.job.completion.done.connect(self.finished)
            self.controls()
            self.pool.start(self.job)

        def refresh(self) -> None:
            self.start(
                "inventory",
                lambda: {
                    "view": self.api.read(),
                    "saved": self.journal.load(client.connection.workspace_id, principal),
                },
            )

        def selected_session(self) -> dict[str, Any] | None:
            items = self.sessions.selectedItems()
            return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

        def command(self, action: str) -> None:
            if (
                self.view is None
                or self.pending is not None
                or self.job is not None
                or not self.confirm.isChecked()
            ):
                return
            common = {
                "requestId": str(uuid4()),
                "action": action,
                "confirm": True,
                "connectionRequestId": connection["requestId"],
                "connectionId": connection["receipt"]["connectionId"],
                "nodeId": connection["nodeId"],
            }
            if action == "launch":
                index = self.recipes.currentIndex()
                if not 0 <= index < len(self.view["recipes"]):
                    return
                recipe = self.view["recipes"][index]
                selected = {
                    **common,
                    **{
                        key: self.view[key]
                        for key in ("profileSha256", "environmentSha256", "guiEpoch")
                    },
                    **{key: recipe[key] for key in ("operationId", "installationSha256")},
                }
            else:
                current = self.selected_session()
                if current is None:
                    return
                selected = {**common, "sessionId": current["sessionId"]}
            self.pending = review(selected)
            self.confirm.setChecked(False)
            self.resubmit()

        def resubmit(self) -> None:
            if self.pending is None or self.job is not None:
                return
            selected = dict(self.pending)

            def work() -> Any:
                self.journal.save(client.connection.workspace_id, principal, selected)
                return self.api.command(selected)

            self.start("command", work)

        def recover(self) -> None:
            if self.pending is not None:
                selected = dict(self.pending)
                self.start("status", lambda: self.api.command(selected, status=True))

        def finished(self, response: Any) -> None:
            self.job = None
            if self.invalidated:
                return
            value, error = response
            if error:
                self.view = None
                self.recipes.clear()
                self.sessions.clear()
                self.status.setText(
                    str(NativeSettingsError(error))
                    + " The original review is retained; inspect it before starting another application."
                )
            elif self.kind == "inventory":
                self.view = value["view"]
                self.sessions.clear()
                self.recipes.clear()
                names = {item["operationId"]: item["name"] for item in self.view["recipes"]}
                for recipe in self.view["recipes"]:
                    self.recipes.addItem(recipe["name"] + " · " + recipe["version"])
                known = set()
                for current in self.view["sessions"]:
                    known.add(current["sessionId"])
                    item = QTreeWidgetItem(
                        [
                            names.get(current["operationId"], "Retained application"),
                            current["state"].replace("_", " "),
                            current["sessionId"],
                            str(current["pid"] or "—"),
                        ]
                    )
                    item.setData(0, Qt.ItemDataRole.UserRole, current)
                    self.sessions.addTopLevelItem(item)
                if self.pending is None:
                    unresolved = [
                        row
                        for row in value["saved"]
                        if row["nodeId"] == connection["nodeId"]
                        and row["action"] == "launch"
                        and row["requestId"] not in known
                    ]
                    if unresolved:
                        self.pending = unresolved[0]
                self.status.setText(
                    "Native display ready. Applications have a "
                    + str(self.view["maxSessionSeconds"] // 60)
                    + " minute maximum lifetime. Detach leaves their processes running."
                )
            else:
                current = value["session"]
                self.status.setText(
                    "Original application "
                    + current["sessionId"]
                    + " · "
                    + current["state"].replace("_", " ")
                    + " · "
                    + current["reason"].replace("_", " ")
                )
                self.pending = None
                self.refresh()
            self.controls()

        def attach(self) -> None:
            if self.view is None or self.invalidated:
                return
            if self.viewer is not None:
                self.viewer.show_windows()
                return
            try:
                from potbot.desktop_remote_viewer import create_viewer

                self.viewer = create_viewer(self, self.api, self.view["guiEpoch"])
                self.status.setText(
                    "Attached read-only. Enable input separately to control these windows."
                )
            except Exception:
                self.status.setText(
                    "The native window viewer is unavailable. Reconcile its installed Qt and pinned Xpra HTML5 assets."
                )
            self.controls()

        def input(self) -> None:
            if self.viewer is not None:
                self.viewer.toggle_input()
                self.input_button.setText("Enable / release input")

        def detach(self) -> None:
            viewer, self.viewer = self.viewer, None
            if viewer is not None:
                viewer.close()
                self.status.setText(
                    "Viewer detached. The original application processes remain running; Stop requires a separate action."
                )
            self.controls()

        def controls(self, *_args: Any) -> None:
            enabled = self.job is None and not self.invalidated
            permissions = self.view["permissions"] if self.view else []
            reviewed = enabled and self.confirm.isChecked() and self.pending is None
            self.refresh_button.setEnabled(enabled)
            self.confirm.setEnabled(enabled and self.view is not None)
            self.launch_button.setEnabled(
                reviewed
                and bool(self.view and self.view["recipes"])
                and "apps.launch" in permissions
            )
            self.stop_button.setEnabled(
                reviewed and self.selected_session() is not None and "apps.terminate" in permissions
            )
            self.recover_button.setEnabled(enabled and self.pending is not None)
            self.retry_button.setEnabled(enabled and self.pending is not None)
            self.attach_button.setEnabled(
                enabled and self.view is not None and "apps.view" in permissions
            )
            self.input_button.setEnabled(
                enabled and self.viewer is not None and "apps.input" in permissions
            )
            self.detach_button.setEnabled(self.viewer is not None)

        def invalidate_scope(self) -> None:
            self.invalidated = True
            self.detach()
            self.status.setText(
                "Connection or workspace authorization changed. Reconnect before controlling applications."
            )
            self.controls()

        def closeEvent(self, event: Any) -> None:
            self.invalidate_scope()
            super().closeEvent(event)

    return ApplicationsWindow()
