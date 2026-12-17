"""Python GUI Connect controls over the existing scoped native settings client."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.desktop_provisioning_state import ProvisioningJournal
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError
from potbot.domain.remote_connections import review


class ConnectionJournal(ProvisioningJournal):
    maximum = 4096

    @staticmethod
    def validate(value: Any) -> dict[str, Any]:
        return review(value)

    @staticmethod
    def scope(value: dict[str, Any], workspace: str, principal: str) -> bool:
        from potbot.tools.remote_planning import public_uuid

        public_uuid(workspace)
        public_uuid(principal)
        review(value)
        return True


def create_connection_panel(
    parent: Any, client: NativeSettingsClient, principal: str, *, directory: Path
) -> Any:
    from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
    from PySide6.QtWidgets import (
        QCheckBox,
        QHBoxLayout,
        QLabel,
        QPlainTextEdit,
        QPushButton,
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

    class ConnectionPanel(QWidget):  # type: ignore[misc, unused-ignore]
        readinessChanged = Signal(object)
        busyChanged = Signal(bool)

        def __init__(self) -> None:
            super().__init__(parent)
            self.setObjectName("remoteConnectPanel")
            self.preparation: dict[str, Any] | None = None
            self.selected: dict[str, Any] | None = None
            self.progress: dict[str, Any] | None = None
            self.job: Any = None
            self.invalidated = False
            self.epoch = self.work_epoch = 0
            self.journal = ConnectionJournal(directory)
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            self.timer = QTimer(self)
            self.timer.setInterval(1500)
            self.timer.timeout.connect(self.refresh)
            self.expiry = QTimer(self)
            self.expiry.setInterval(1000)
            self.expiry.timeout.connect(self._expire)
            self.expiry.start()
            layout = QVBoxLayout(self)
            self.summary = QLabel(
                "Complete Prepare, then connect this machine under the existing Syn operator."
            )
            self.summary.setTextFormat(Qt.TextFormat.PlainText)
            self.summary.setWordWrap(True)
            layout.addWidget(self.summary)
            self.confirm = QCheckBox(
                "Approve connecting to the reviewed native Syn and workspace runner services"
            )
            self.confirm.setObjectName("remoteConfirmConnect")
            self.confirm.setChecked(False)
            self.confirm.toggled.connect(self.controls)
            layout.addWidget(self.confirm)
            actions = QHBoxLayout()
            self.connect_button = QPushButton("Connect workspace")
            self.connect_button.setObjectName("remoteConnect")
            self.connect_button.clicked.connect(lambda: self.submit("connect"))
            self.reconnect_button = QPushButton("Reconnect existing identities")
            self.reconnect_button.clicked.connect(lambda: self.submit("reconnect"))
            self.disconnect_button = QPushButton("Disconnect")
            self.disconnect_button.clicked.connect(lambda: self.submit("disconnect"))
            self.refresh_button = QPushButton("Refresh connection")
            self.refresh_button.clicked.connect(self.refresh)
            self.resubmit_button = QPushButton("Resubmit original request")
            self.resubmit_button.clicked.connect(self.resubmit)
            for button in (
                self.connect_button,
                self.reconnect_button,
                self.disconnect_button,
                self.refresh_button,
                self.resubmit_button,
            ):
                actions.addWidget(button)
            layout.addLayout(actions)
            self.status = QPlainTextEdit()
            self.status.setReadOnly(True)
            self.status.setAccessibleName(
                "Authenticated remote connection and native custody progress"
            )
            layout.addWidget(self.status, 1)
            self.handoff = QLabel(
                "Private Syn unlock and enrollment confirmations take place in the native console. Passwords and keys stay outside this window."
            )
            self.handoff.setTextFormat(Qt.TextFormat.PlainText)
            self.handoff.setWordWrap(True)
            layout.addWidget(self.handoff)
            self.controls()

        @property
        def busy(self) -> bool:
            return self.job is not None

        def set_preparation(self, progress: dict[str, Any]) -> None:
            if (
                self.busy
                or self.invalidated
                or progress.get("state") != "prepared"
                or not progress.get("receipt")
            ):
                return
            if self.preparation and self.preparation["requestId"] == progress["requestId"]:
                return
            self.timer.stop()
            self.epoch += 1
            self.preparation, self.selected, self.progress = progress, None, None
            self.confirm.setChecked(False)
            self.summary.setText(
                "Prepared workspace · manifest "
                + progress["receipt"]["manifestSha256"]
                + "\nConnect retains this preparation and the existing operator; native private confirmations may be required."
            )
            self.status.setPlainText(
                "Bootstrap prepared. Native enrollment and installed services are required before connecting."
            )
            self.readinessChanged.emit(None)
            self.controls()
            self.start(
                "recover",
                lambda: {
                    "saved": self.journal.load(client.connection.workspace_id, principal),
                    "remote": client.read_connections(principal),
                },
            )

        def clear_preparation(self) -> None:
            if self.invalidated:
                return
            self.timer.stop()
            self.epoch += 1
            self.preparation = self.selected = self.progress = None
            self.confirm.setChecked(False)
            self.readinessChanged.emit(None)
            self.controls()

        def start(self, kind: str, work: Any) -> None:
            if self.busy or self.invalidated:
                return
            self.kind = kind
            self.work_epoch = self.epoch
            self.job = Task(work)
            self.job.completion.done.connect(self.finished)
            self.busyChanged.emit(True)
            self.controls()
            self.pool.start(self.job)

        def submit(self, action: str) -> None:
            if (
                self.busy
                or not self.preparation
                or not self.confirm.isChecked()
                or self.invalidated
            ):
                return
            if self.selected and self.progress is None:
                # Uncertain submission keeps the same idempotency key. A new
                # Connect request cannot hide an unobserved earlier outcome.
                return
            selected = review(
                {
                    "requestId": str(uuid4()),
                    "action": action,
                    "confirm": True,
                    "prepareRequestId": self.preparation["requestId"],
                    "prepareReviewSha256": self.preparation["reviewSha256"],
                    "prepareReceiptSha256": self.preparation["receiptSha256"],
                }
            )
            self.selected, self.progress = selected, None
            self.readinessChanged.emit(None)
            self.resubmit()

        def resubmit(self) -> None:
            if self.busy or self.invalidated or not self.selected or self.progress is not None:
                return
            selected = json.loads(json.dumps(self.selected))
            self.status.setPlainText("Retaining the exact connection review before submission…")

            def work() -> dict[str, Any]:
                self.journal.save(client.connection.workspace_id, principal, selected)
                return client.connection_operation(principal, selected, submit=True)

            self.start("submit", work)

        def refresh(self) -> None:
            if self.selected and not self.busy and not self.invalidated:
                selected = json.loads(json.dumps(self.selected))
                self.start("refresh", lambda: client.connection_operation(principal, selected))

        def finished(self, result: Any) -> None:
            self.job = None
            value, error = result
            if self.invalidated or self.work_epoch != self.epoch:
                self.controls()
                self.busyChanged.emit(False)
                return
            if error:
                self.timer.stop()
                self.progress = None
                self.readinessChanged.emit(None)
                self.status.setPlainText(
                    str(NativeSettingsError(error))
                    + "\nThe original request is retained. Refresh first; resubmit only that same request if needed."
                )
            elif self.kind == "recover":
                assert self.preparation is not None
                rows = [
                    row
                    for row in value["remote"]["requests"]
                    if row["review"]["prepareRequestId"] == self.preparation["requestId"]
                ]
                saved = [
                    row
                    for row in value["saved"]
                    if row["prepareRequestId"] == self.preparation["requestId"]
                ]
                if rows:
                    self.selected = rows[0]["review"]
                    self.render_connection(rows[0])
                elif saved:
                    self.selected = saved[0]
                    self.status.setPlainText(
                        "Original connection review recovered. Refresh status to reconcile it; no request was sent automatically."
                    )
            else:
                self.render_connection(value)
            self.controls()
            self.busyChanged.emit(False)

        def render_connection(self, value: dict[str, Any]) -> None:
            self.progress = value
            lines = [
                "Request: " + value["requestId"],
                "State: " + value["state"].replace("_", " "),
                "Result: " + value["reason"].replace("_", " "),
            ]
            if value["receipt"]:
                observed = value["receipt"]
                lines += [
                    "Syn peer: " + observed["peerId"],
                    "Remote identity: " + observed["remoteNodeSha256"],
                    "Authenticated until: " + observed["expiresAt"],
                ]
                lines += [
                    name.title()
                    + ": "
                    + ("ready" if ready and value["state"] == "connected" else "unavailable")
                    for name, ready in observed["capabilities"].items()
                ]
            self.status.setPlainText("\n".join(lines))
            self.readinessChanged.emit(value if value["state"] == "connected" else None)
            if value["state"] not in {"blocked", "disconnected", "revoked", "needs_reconciliation"}:
                self.timer.start()
            else:
                self.timer.stop()

        def _expire(self) -> None:
            if self.progress and self.selected and not self.invalidated:
                from uuid import UUID

                from potbot.domain.auth import WorkspaceContext
                from potbot.domain.remote_connections import progress

                current = progress(
                    self.progress,
                    self.selected,
                    WorkspaceContext(UUID(client.connection.workspace_id), UUID(principal)),
                )
                if current["state"] != self.progress["state"]:
                    self.render_connection(current)
                    self.controls()

        def controls(self, *_args: Any) -> None:
            enabled = not self.busy and not self.invalidated
            reviewed = enabled and self.preparation is not None and self.confirm.isChecked()
            uncertain = self.selected is not None and self.progress is None
            self.confirm.setEnabled(enabled and self.preparation is not None)
            self.connect_button.setEnabled(
                reviewed
                and not uncertain
                and (not self.progress or self.progress["state"] != "connected")
            )
            self.reconnect_button.setEnabled(
                reviewed and self.progress is not None and not uncertain
            )
            self.disconnect_button.setEnabled(
                reviewed
                and self.progress is not None
                and self.progress["state"] not in {"disconnected", "revoked"}
            )
            self.refresh_button.setEnabled(enabled and self.selected is not None)
            self.resubmit_button.setEnabled(enabled and uncertain)

        def invalidate_scope(self) -> None:
            self.invalidated = True
            self.timer.stop()
            self.expiry.stop()
            self.readinessChanged.emit(None)
            self.controls()

    return ConnectionPanel()
