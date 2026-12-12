"""Lazy Qt operations pane. Only the GUI thread touches controls."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from potbot.api.native_operations import ACTIVE, FINAL, OperationError, Operations, home


def create_operations_widget(
    parent: Any, load: Callable[[], Operations] = lambda: Operations(home())
) -> Any:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QComboBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )

    class Panel(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.session: Operations | None = None
            self.pool = ThreadPoolExecutor(max_workers=1)
            self.destroyed.connect(lambda: self.pool.shutdown(wait=False, cancel_futures=True))
            self.future: Future[Any] | None = None
            self.action = ""
            self.page_cursor = ""
            self.query = ""
            layout = QVBoxLayout(self)
            self.xpra = QLabel("Xpra status pending")
            layout.addWidget(self.xpra)
            self.search = QLineEdit()
            self.search.setPlaceholderText("Search Home capabilities")
            self.find_button = QPushButton("Search")
            self.search.returnPressed.connect(self.find_button.click)
            self.find_button.clicked.connect(lambda: self.lookup(False))
            self.more = QPushButton("Next page")
            self.more.clicked.connect(lambda: self.lookup(True))
            self.row(layout, self.search, self.find_button, self.more)
            self.items = QComboBox()
            self.items.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.open_op = QPushButton("Inspect")
            self.open_op.clicked.connect(self.select)
            self.row(layout, self.items, self.open_op)
            self.info = QLabel("Choose a capability and inspect its launch requirements.")
            self.info.setTextFormat(Qt.TextFormat.PlainText)
            self.info.setWordWrap(True)
            layout.addWidget(self.info)
            self.draft = QPlainTextEdit()
            self.draft.setPlaceholderText(
                "Request JSON appears here. Supply an active episode ID and complete the input."
            )
            self.draft.textChanged.connect(self.controls)
            layout.addWidget(self.draft)
            self.check = QPushButton("Check request")
            self.launch = QPushButton("Launch")
            self.retry = QPushButton("Retry same request")
            self.row(layout, self.check, self.launch, self.retry)
            self.identity = QLineEdit()
            self.identity.setPlaceholderText("Job UUID to reopen or refresh")
            self.identity.textChanged.connect(self.controls)
            self.refresh = QPushButton("Refresh job")
            self.refresh.clicked.connect(self.inspect)
            self.cancel = QPushButton("Cancel job")
            self.row(layout, self.identity, self.refresh, self.cancel)
            for button, action in [
                (self.check, "checks"),
                (self.launch, "runs"),
                (self.cancel, "cancel"),
                (self.retry, "retry"),
            ]:
                button.clicked.connect(lambda checked=False, a=action: self.confirm(a))
            self.status = QLabel("Search to connect to Home.")
            self.status.setTextFormat(Qt.TextFormat.PlainText)
            self.status.setWordWrap(True)
            layout.addWidget(self.status)
            self.output = QPlainTextEdit()
            self.output.setReadOnly(True)
            layout.addWidget(self.output)
            self.result = QPushButton("Read result")
            self.result.clicked.connect(self.read)
            self.save_text = QPushButton("Save output")
            self.save_artifact = QPushButton("Verify and save artifact")
            self.save_text.clicked.connect(lambda: self.save(False))
            self.save_artifact.clicked.connect(lambda: self.save(True))
            self.row(layout, self.result, self.save_text, self.save_artifact)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.finish)
            self.validity = QTimer(self)
            self.validity.timeout.connect(self.controls)
            self.validity.start(2000)
            self.poll = QTimer(self)
            self.poll.setSingleShot(True)
            self.poll.timeout.connect(self.auto)
            self.controls()

        @staticmethod
        def row(layout: Any, *widgets: Any) -> None:
            line = QHBoxLayout()
            for widget in widgets:
                line.addWidget(widget)
            layout.addLayout(line)

        def controls(self) -> None:
            idle = self.future is None
            session = self.session if idle else None
            pending = bool(session and session.pending)
            free = idle and not pending
            job = session.job if session else {}
            selected = bool(session and session.contract and free)
            match = selected and bool(job) and self.identity.text().strip() == job.get("id")
            self.search.setEnabled(free)
            self.find_button.setEnabled(free)
            self.more.setEnabled(free and bool(self.page_cursor))
            self.items.setEnabled(free)
            self.open_op.setEnabled(free and self.items.count() > 0)
            self.identity.setReadOnly(not selected)
            self.refresh.setEnabled(selected and bool(self.identity.text().strip()))
            self.draft.setReadOnly(not selected)
            self.check.setEnabled(bool(selected and session and session.contract["supported"]))
            self.launch.setEnabled(
                bool(match and session and session.usable(self.draft.toPlainText()))
            )
            self.retry.setVisible(pending)
            self.cancel.setEnabled(match and job["state"] in ACTIVE[:2])
            self.result.setEnabled(match and job["state"] in FINAL)
            self.save_text.setEnabled(
                bool(match and session and session.result.get("truncated") is False)
            )
            self.save_artifact.setEnabled(
                bool(match and session and session.result.get("artifact"))
            )

        def start(self, action: str, call: Callable[[], Any]) -> None:
            if self.future is not None:
                return
            self.poll.stop()
            self.action = action
            self.status.setText("Waiting for Home...")
            self.future = self.pool.submit(call)
            self.controls()
            self.timer.start(75)

        def lookup(self, more: bool) -> None:
            query = self.query if more else self.search.text().strip()
            cursor = self.page_cursor if more else ""
            current = self.session

            def fetch() -> Any:
                session = current or load()
                return session, query, session.search(query, cursor)

            self.start("search", fetch)

        def select(self) -> None:
            session, item = self.session, self.items.currentData()
            if session and item:
                if self.draft.document().isModified() and not self.ask(
                    "Discard the current request edits?"
                ):
                    return
                self.start("select", lambda: session.select(item))

        def inspect(self) -> None:
            session, identity = self.session, self.identity.text().strip()
            if session:
                self.start("inspect", lambda: session.inspect(identity))

        def auto(self) -> None:
            if (
                self.isVisible()
                and self.session
                and self.identity.text().strip() == self.session.job.get("id")
            ):
                self.inspect()

        def ask(self, message: str) -> bool:
            dialog = QMessageBox(self)
            dialog.setWindowTitle("Home operations")
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setText(message)
            dialog.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            return bool(dialog.exec() == QMessageBox.StandardButton.Yes)

        def confirm(self, action: str) -> None:
            session, draft = self.session, self.draft.toPlainText()
            if not session:
                return
            details = {
                "checks": "Submit this request for worker checks?",
                "runs": "Launch this checked job using the episode budget?",
                "cancel": "Request cancellation of job " + str(session.job.get("id")) + "?",
                "retry": "The outcome is unknown. Resend the identical request with its original key?",
            }
            self.poll.stop()
            message = details[action] + "\n" + session.contract["reference"]
            if action in ("checks", "runs"):
                message += "\n" + draft
            if self.ask(message):
                self.start(action, lambda: session.mutate(action, draft, confirmed=True))
            elif session.job.get("state") in ACTIVE:
                self.poll.start(3000)

        def read(self) -> None:
            if self.session:
                self.start("result", self.session.read_result)

        def save(self, artifact: bool) -> None:
            session = self.session
            filename, _ = QFileDialog.getSaveFileName(
                self, "Save to a new file", "artifact.bin" if artifact else "output.txt"
            )
            if filename and session:
                self.start("save", lambda: session.save(Path(filename), artifact=artifact))

        def finish(self) -> None:
            if self.future is None or not self.future.done():
                return
            self.timer.stop()
            future, self.future = self.future, None
            try:
                value = future.result()
                if self.action == "search":
                    self.session, self.query, page = value
                    self.items.clear()
                    for item in page["items"]:
                        self.items.addItem(
                            f"{item['kind']} / {item['name']} ({item['state']})", item
                        )
                    self.page_cursor = page["nextCursor"] or ""
                    self.status.setText(
                        f"{self.items.count()} capabilities on this page. Inspect to switch."
                    )
                elif self.action == "save":
                    self.status.setText("Saved to a new file.")
                elif self.session:
                    session = self.session
                    if self.action == "select":
                        contract = session.contract
                        self.info.setText(
                            contract["reference"]
                            + " / "
                            + self.items.currentData()["state"]
                            + "\n"
                            + ", ".join(contract["reasonCodes"])
                        )
                        self.draft.setPlainText(value)
                        self.identity.clear()
                        self.output.clear()
                        self.status.setText(
                            "Complete the request or reopen an owned job."
                            if value
                            else "No installed execution route."
                        )
                    else:
                        job = session.job
                        self.identity.setText(job["id"])
                        self.status.setText(
                            job["job_type"]
                            + " / "
                            + job["state"]
                            + " "
                            + str(job.get("error_code") or "")
                        )
                        self.output.setPlainText(
                            json.dumps(
                                session.result
                                or {
                                    k: job.get(k)
                                    for k in (
                                        "progress",
                                        "result",
                                        "selected_models",
                                        "cancellation_requested",
                                    )
                                },
                                indent=2,
                                ensure_ascii=False,
                            )
                        )
                        if session.result:
                            result = session.result
                            self.output.setPlainText(
                                result["output"]
                                + ("\n[Output truncated]" if result["truncated"] else "")
                                + "\n"
                                + (result.get("artifactText") or "")
                                + (
                                    "\n[Artifact preview truncated]"
                                    if result.get("artifactTruncated")
                                    else ""
                                )
                                + "\n"
                                + json.dumps(result.get("artifact") or {}, indent=2)
                            )
                        if job["state"] in ACTIVE:
                            self.poll.start(3000)
            except Exception as error:
                message = "Unable to verify the response. Check Home and the job UUID."
                if isinstance(error, OperationError):
                    message = str(error)
                elif isinstance(error, FileExistsError):
                    message = "Choose a new filename. Existing files are preserved."
                if self.session and self.session.pending:
                    message = "Outcome unknown. Retry here with the original key before closing this window."
                self.status.setText(message)
            self.controls()

    return Panel()
