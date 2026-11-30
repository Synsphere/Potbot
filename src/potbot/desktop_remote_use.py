"""Native remote inventories, selected Home job launch, recovery and results."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.desktop_provisioning_state import ProvisioningJournal
from potbot.desktop_remote_use_client import RemoteUseClient
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError
from potbot.domain.remote_use import run_review


class RunJournal(ProvisioningJournal):
    maximum = 4096

    @staticmethod
    def validate(value: Any) -> dict[str, Any]:
        return run_review(value)

    @staticmethod
    def scope(value: dict[str, Any], workspace: str, principal: str) -> bool:
        from potbot.tools.remote_planning import public_uuid

        public_uuid(workspace)
        public_uuid(principal)
        run_review(value)
        return True


def create_remote_use_panel(
    parent: Any, client: NativeSettingsClient, principal: str, *, directory: Path
) -> Any:
    from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QPlainTextEdit,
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

    class UsePanel(QWidget):  # type: ignore[misc, unused-ignore]
        busyChanged = Signal(bool)

        def __init__(self) -> None:
            super().__init__(parent)
            self.setObjectName("remoteUsePanel")
            self.connection: dict[str, Any] | None = None
            self.view: dict[str, Any] | None = None
            self.selected: dict[str, Any] | None = None
            self.job: Any = None
            self.invalidated = False
            self.kind = ""
            self.epoch = self.work_epoch = 0
            self.run_progress: dict[str, Any] | None = None
            self.app_window: Any = None
            self.api = RemoteUseClient(client)
            self.journal = RunJournal(directory)
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            self.timer = QTimer(self)
            self.timer.setInterval(1500)
            self.timer.timeout.connect(self.refresh_run)
            layout = QVBoxLayout(self)
            self.notice = QLabel(
                "Connect this workspace to inspect its native tools, models and application recipes."
            )
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)
            self.refresh_button = QPushButton("Refresh remote inventory and task checks")
            self.refresh_button.clicked.connect(self.refresh)
            layout.addWidget(self.refresh_button)
            self.items = QTreeWidget()
            self.items.setObjectName("remoteUseInventory")
            self.items.setHeaderLabels(["Name", "Kind", "Version", "Qualification"])
            self.items.setRootIsDecorated(False)
            self.items.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for column in (1, 2, 3):
                self.items.header().setSectionResizeMode(
                    column, QHeaderView.ResizeMode.ResizeToContents
                )
            layout.addWidget(self.items, 1)
            self.choices = QComboBox()
            self.choices.setAccessibleName("Checked Home tasks bound to this remote node")
            self.choices.currentIndexChanged.connect(self.controls)
            layout.addWidget(self.choices)
            self.confirm = QCheckBox("Run the selected checked task on this remote workspace")
            self.confirm.toggled.connect(self.controls)
            layout.addWidget(self.confirm)
            actions = QHBoxLayout()
            self.run_button = QPushButton("Run checked task")
            self.run_button.setObjectName("remoteRunTask")
            self.run_button.clicked.connect(self.launch)
            self.retry_button = QPushButton("Resubmit original run request")
            self.retry_button.clicked.connect(self.resubmit)
            self.status_button = QPushButton("Refresh Home job")
            self.status_button.clicked.connect(self.refresh_run)
            self.result_button = QPushButton("Show result")
            self.result_button.clicked.connect(self.result)
            self.applications_button = QPushButton("Manage application windows")
            self.applications_button.setObjectName("remoteManageApplications")
            self.applications_button.clicked.connect(self.open_applications)
            for button in (
                self.run_button,
                self.retry_button,
                self.status_button,
                self.result_button,
                self.applications_button,
            ):
                actions.addWidget(button)
            layout.addLayout(actions)
            self.output = QPlainTextEdit()
            self.output.setReadOnly(True)
            self.output.setAccessibleName("Remote Home job status and verified result")
            layout.addWidget(self.output, 1)
            self.controls()

        def open_applications(self) -> None:
            if self.connection is None or self.invalidated or self.busy:
                return
            if self.app_window is None or self.app_window.invalidated:
                from potbot.desktop_remote_applications import create_application_window

                self.app_window = create_application_window(
                    self.window(),
                    client,
                    principal,
                    self.connection,
                    directory=directory / "applications",
                )
            self.app_window.show()
            self.app_window.raise_()

        @property
        def busy(self) -> bool:
            return self.job is not None

        def set_connection(self, value: dict[str, Any] | None) -> None:
            if self.invalidated:
                return
            old = self.connection
            self.connection = value
            if (old is None) != (value is None) or (
                old is not None
                and value is not None
                and old["receipt"]["connectionId"] != value["receipt"]["connectionId"]
            ):
                self.epoch += 1
                if self.app_window is not None:
                    self.app_window.invalidate_scope()
                    self.app_window.close()
                    self.app_window = None
            if value is None:
                self.view = None
                self.items.clear()
                self.choices.clear()
                self.notice.setText(
                    "Remote readiness is unavailable. Reconnect before starting more work; retained Home jobs can still be inspected."
                )
            elif old is None or old["receipt"]["connectionId"] != value["receipt"]["connectionId"]:
                self.view = None
                self.refresh()
            self.controls()

        def start(self, kind: str, work: Any) -> None:
            if self.busy or self.invalidated:
                return
            self.kind, self.job = kind, Task(work)
            self.work_epoch = self.epoch
            self.job.completion.done.connect(self.finished)
            self.busyChanged.emit(True)
            self.controls()
            self.pool.start(self.job)

        def refresh(self) -> None:
            if not self.connection or self.busy:
                return
            connection = self.connection
            self.start(
                "inventory",
                lambda: {
                    "view": self.api.read(principal, connection),
                    "saved": self.journal.load(client.connection.workspace_id, principal),
                },
            )

        def launch(self) -> None:
            if (
                not self.connection
                or not self.view
                or self.busy
                or not self.confirm.isChecked()
                or self._run_pending()
            ):
                return
            index = self.choices.currentIndex()
            if not 0 <= index < len(self.view["checks"]):
                return
            choice = self.view["checks"][index]
            self.selected = run_review(
                {
                    "requestId": str(uuid4()),
                    "connectionRequestId": self.connection["requestId"],
                    "connectionId": self.connection["receipt"]["connectionId"],
                    "nodeId": self.connection["nodeId"],
                    "confirm": True,
                    **{
                        name: choice[name]
                        for name in (
                            "selectionId",
                            "checkJobId",
                            "bindingSha256",
                            "profileSha256",
                            "operationId",
                        )
                    },
                }
            )
            self.run_progress = None
            self.confirm.setChecked(False)
            self.resubmit()

        def resubmit(self) -> None:
            if self.busy or not self.selected or self.run_progress is not None:
                return
            selected = dict(self.selected)

            def work() -> dict[str, Any]:
                self.journal.save(client.connection.workspace_id, principal, selected)
                return self.api.run(principal, selected)

            self.start("run", work)

        def refresh_run(self) -> None:
            if not self.busy and self.selected:
                selected = dict(self.selected)
                self.start("status", lambda: self.api.run(principal, selected, status=True))

        def result(self) -> None:
            if not self.busy and self.selected and self.run_progress:
                selected = dict(self.selected)
                self.start("result", lambda: self.api.result(principal, selected))

        def finished(self, response: Any) -> None:
            self.job = None
            if self.invalidated:
                self.busyChanged.emit(False)
                return
            if self.kind == "inventory" and self.work_epoch != self.epoch:
                self.controls()
                self.busyChanged.emit(False)
                return
            value, error = response
            if error:
                self.timer.stop()
                self.output.setPlainText(
                    str(NativeSettingsError(error))
                    + "\nNo new run was confirmed. Recover the retained original request before starting another."
                )
            elif self.kind == "inventory":
                self.view = value["view"]
                self.items.clear()
                observed = self.view["inventory"]
                for item in observed["items"] if observed else []:
                    self.items.addTopLevelItem(
                        QTreeWidgetItem(
                            [item["name"], item["kind"], item["version"], item["qualification"]]
                        )
                    )
                self.choices.clear()
                for choice in self.view["checks"]:
                    self.choices.addItem(
                        "Task "
                        + choice["episodeId"][:8]
                        + " · "
                        + choice["name"]
                        + " · check until "
                        + choice["expiresAt"]
                    )
                self.notice.setText(
                    "Native inventory for node "
                    + self.view["connection"]["nodeId"]
                    + (
                        ". Tasks are rechecked for permissions, budgets and installation pins when run."
                        if observed
                        else ". Waiting for a fresh native inventory observation."
                    )
                )
                saved = [
                    row
                    for row in value["saved"]
                    if self.connection and row["nodeId"] == self.connection["nodeId"]
                ]
                if self.selected is None and saved:
                    self.selected = saved[0]
                    self.output.setPlainText(
                        "Original run request recovered. Refresh its Home job; nothing was submitted automatically."
                    )
            elif self.kind == "result":
                if not self.run_progress or value["jobId"] != self.run_progress["job"]["id"]:
                    self.output.setPlainText("The result did not match the retained Home job.")
                else:
                    self.output.setPlainText(
                        value["text"] + ("\n[Preview truncated]" if value["truncated"] else "")
                    )
            else:
                self.run_progress = value
                assert self.selected is not None
                if self.view:
                    self.view["checks"] = [
                        row
                        for row in self.view["checks"]
                        if row["checkJobId"] != self.selected["checkJobId"]
                    ]
                    self.choices.clear()
                    # A confirmed check is single-use. A fresh inventory read
                    # supplies any remaining checks with their original indexes.
                    self.view = None
                job = value["job"]
                self.output.setPlainText(
                    "Home job: "
                    + job["id"]
                    + "\nState: "
                    + job["state"]
                    + ("\nResult: " + job["error_code"] if job["error_code"] else "")
                )
                if job["state"] in {"queued", "running", "cancelling"}:
                    self.timer.start()
                else:
                    self.timer.stop()
            self.controls()
            self.busyChanged.emit(False)

        def _run_pending(self) -> bool:
            return self.selected is not None and (
                self.run_progress is None
                or self.run_progress["job"]["state"] in {"queued", "running", "cancelling"}
            )

        def controls(self, *_args: Any) -> None:
            enabled = not self.busy and not self.invalidated
            uncertain = self.selected is not None and self.run_progress is None
            self.refresh_button.setEnabled(enabled and self.connection is not None)
            self.applications_button.setEnabled(enabled and self.connection is not None)
            self.choices.setEnabled(enabled and bool(self.view and self.view["checks"]))
            self.confirm.setEnabled(enabled and self.connection is not None)
            self.run_button.setEnabled(
                enabled
                and self.connection is not None
                and bool(self.view and self.view["checks"])
                and self.confirm.isChecked()
                and not self._run_pending()
            )
            self.retry_button.setEnabled(enabled and uncertain)
            self.status_button.setEnabled(enabled and self.selected is not None)
            self.result_button.setEnabled(
                enabled
                and self.run_progress is not None
                and self.run_progress["job"]["state"] in {"succeeded", "failed", "indeterminate"}
            )

        def invalidate_scope(self) -> None:
            self.invalidated = True
            if self.app_window is not None:
                self.app_window.invalidate_scope()
                self.app_window.close()
                self.app_window = None
            self.timer.stop()
            self.connection = self.view = None
            self.items.clear()
            self.choices.clear()
            self.controls()

    return UsePanel()
