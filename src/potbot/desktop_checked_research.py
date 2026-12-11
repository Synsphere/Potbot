"""Native inspection of the same checked research runs shown in Home."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from typing import Any
from urllib.parse import urlencode

from potbot.desktop_settings_client import (
    NativeConnection,
    NativeSettingsError,
    Transport,
    _choice,
    _hash,
    _json,
    _object,
    _text,
    _uuid,
    http_transport,
    load_native_clients,
)
from potbot.desktop_state import WEB_UI_URL
from potbot.domain.serialization import content_hash

ROLES = ("hypothesis_generator", "critic", "synthesizer")
STATES = ("active", "completed", "blocked", "interrupted")
TOKEN_LIMIT = {
    "retry_available": "The stage reached its output token limit. A shorter retry is available.",
    "retry_in_progress": "This stage is using a shorter prompt under the same limits.",
    "retry_exhausted": "The shorter retry also reached its output token limit.",
}
SELECTION_REASONS = {
    "declared_order": "Reviewed route order",
    "comparison_trial": "Comparison trial",
    "verified_alternative": "Verified alternative",
    "no_new_comparison": "No new comparison",
    "repeated_input_trial": "Repeated-input trial",
    "lower_verified_cost": "Lower verified cost",
    "lower_reported_tokens": "Fewer reported tokens",
    "signed_protected_study": "Signed protected study",
}
ASSESSMENTS = {
    "verified_against_frozen_records": "Verified against frozen records",
    "not_evaluated": "Semantic correctness has not been evaluated",
}


@dataclass(frozen=True)
class ResearchStage:
    model: str
    reason: str
    candidates: tuple[tuple[str, str], ...]
    receipt: tuple[str, str] | None


@dataclass(frozen=True)
class ResearchRun:
    workspace_id: str
    run_id: str
    state: str
    stage_index: int
    stages: tuple[ResearchStage, ...]
    token_limit: str | None
    error_code: str | None
    answer: str | None
    assessment: str | None

    @property
    def workbench_url(self) -> str:
        query = urlencode({"workspace": self.workspace_id, "run": self.run_id})
        return f"{WEB_UI_URL}/checked-reasoning?{query}"


def _receipt(value: Any) -> tuple[str, str]:
    row = _object(value)
    return _uuid(row["decision_id"]), _hash(row["output_sha256"])


def _stage(history: Any, choice: Any, role: str, receipt: tuple[str, str] | None) -> ResearchStage:
    model = reason = ""
    if history is not None:
        row = _object(history)
        if row["step"] != role:
            raise ValueError
        model = _text(row["model"], 512)
    candidates: list[tuple[str, str]] = []
    if choice is not None:
        row = _object(choice)
        selected = _uuid(row["selected_policy_id"])
        options = row["candidates"]
        if not isinstance(options, list) or not 2 <= len(options) <= 3:
            raise ValueError
        seen = set()
        selected_model = ""
        for option in options:
            candidate = _object(option)
            identity = _uuid(candidate["policy_id"])
            name = _text(candidate["model"], 512)
            status = _choice(candidate["status"], ("available", "held", "canary_only"))
            if identity in seen:
                raise ValueError
            seen.add(identity)
            if identity == selected and status == "available":
                selected_model = name
            elif identity != selected:
                candidates.append((name, status))
        if not selected_model:
            raise ValueError
        model = selected_model
        if "learning" in row:
            reason = _choice(_object(row["learning"])["reason"], SELECTION_REASONS)
    return ResearchStage(model, reason, tuple(candidates), receipt)


class CheckedResearchClient:
    """Use the installed workspace identity and owner-scoped, read-only Home routes."""

    def __init__(self, connection: NativeConnection, transport: Transport = http_transport) -> None:
        if connection.principal_id is None:
            raise NativeSettingsError("configuration")
        self.connection = connection
        self.principal = connection.principal_id
        self.transport = transport

    def _get(self, path: str) -> dict[str, Any]:
        status, raw = self.transport(
            "GET",
            self.connection.base + path,
            {
                "Authorization": "Bearer " + self.connection.token,
                "Accept": "application/json",
                "X-Potbot-Workspace": self.connection.workspace_id,
                "X-Potbot-Expected-Principal": self.principal,
            },
            None,
        )
        if status != 200:
            raise NativeSettingsError("scope" if status in {401, 403, 404} else "unavailable")
        return _object(_json(raw))

    def read(self, run_id: str) -> ResearchRun:
        try:
            identity = _uuid(run_id)
        except ValueError:
            raise NativeSettingsError("run_id") from None
        path = f"/v1/ui/checked-reasoning/{identity}"
        try:
            status = self._get(path)
            state = _choice(status["state"], STATES)
            index = status["stage_index"]
            phases = (*ROLES, None)
            if (
                status["run_id"] != identity
                or type(index) is not int
                or not 0 <= index < len(phases)
                or (state == "completed") != (index == len(ROLES))
                or status["phase"] != phases[index]
            ):
                raise ValueError
            completed = status["completed"]
            if not isinstance(completed, list) or len(completed) != index:
                raise ValueError
            receipts = tuple(_receipt(row) for row in completed)
            token_limit = (
                _choice(status["token_limit"], TOKEN_LIMIT) if "token_limit" in status else None
            )
            if token_limit and state != "active":
                raise ValueError
            error = status["error_code"]
            if error is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", _text(error, 80)):
                raise ValueError
            history = status.get("step_history", [None] * len(ROLES))
            if not isinstance(history, list) or len(history) != len(ROLES):
                raise ValueError
            choices = _object(status.get("model_choices", {}))
            if choices.keys() - set(ROLES):
                raise ValueError
            stages = tuple(
                _stage(history[i], choices.get(role), role, receipts[i] if i < index else None)
                for i, role in enumerate(ROLES)
            )
            answer = assessment = None
            if state == "completed":
                result = self._get(path + "/result")
                answer = result["text"]
                if (
                    result["schema"] != "potbot.checked-reasoning-result/1"
                    or result["role"] != "synthesizer"
                    or result["role_contract_valid"] is not True
                    or not isinstance(answer, str)
                    or not 0 < len(answer.encode()) <= 65536
                    or _receipt(result) != receipts[-1]
                    or content_hash(answer) != receipts[-1][1]
                ):
                    raise ValueError
                assessment = _choice(result["semantic_correctness"], ASSESSMENTS)
            return ResearchRun(
                self.connection.workspace_id,
                identity,
                state,
                index,
                stages,
                token_limit,
                error,
                answer,
                assessment,
            )
        except (KeyError, TypeError, ValueError, RecursionError):
            raise NativeSettingsError("invalid_response") from None


def read_local_research(run_id: str) -> ResearchRun:
    for client in load_native_clients():
        if client.connection.principal_id is not None:
            return CheckedResearchClient(client.connection, client.transport).read(run_id)
    raise NativeSettingsError("configuration")


def create_checked_research_widget(
    parent: Any = None, *, read: Callable[[str], ResearchRun] = read_local_research
) -> Any:
    """Open an owned research run without tying up the Qt event loop."""
    from PySide6.QtCore import Qt, QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    results: SimpleQueue[tuple[ResearchRun | None, str]] = SimpleQueue()
    errors = {
        "run_id": "Enter a valid run ID.",
        "scope": "This run is unavailable in the local workspace.",
        "configuration": "The local Home workspace is not configured.",
        "invalid_response": "Home returned inconsistent run evidence. Refresh to inspect again.",
    }

    class CheckedResearchWidget(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.setObjectName("nativeCheckedResearch")
            self.run: ResearchRun | None = None
            layout = QVBoxLayout(self)
            heading = QLabel("Checked research")
            heading.setObjectName("workspaceTitle")
            layout.addWidget(heading)

            toolbar = QHBoxLayout()
            run_label = QLabel("Run ID")
            self.run_id = QLineEdit()
            self.run_id.setObjectName("checkedResearchRunId")
            self.run_id.setMaxLength(36)
            run_label.setBuddy(self.run_id)
            self.inspect = QPushButton("Inspect run")
            self.inspect.setObjectName("inspectCheckedResearch")
            self.open_web = QPushButton("Open in web workbench")
            self.open_web.setEnabled(False)
            toolbar.addWidget(run_label)
            toolbar.addWidget(self.run_id, 1)
            toolbar.addWidget(self.inspect)
            toolbar.addWidget(self.open_web)
            layout.addLayout(toolbar)

            self.notice = QLabel()
            self.notice.setObjectName("checkedResearchStatus")
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)

            self.stages = QTreeWidget()
            self.stages.setObjectName("checkedResearchStages")
            self.stages.setHeaderLabels(["Stage", "Status", "Model"])
            self.stages.setColumnWidth(0, 220)
            self.stages.setColumnWidth(1, 110)
            self.stages.setAlternatingRowColors(True)
            layout.addWidget(self.stages, 1)
            self.answer_label = QLabel()
            layout.addWidget(self.answer_label)
            self.answer = QPlainTextEdit()
            self.answer.setObjectName("checkedResearchAnswer")
            self.answer.setAccessibleName("Original checked result")
            self.answer.setReadOnly(True)
            layout.addWidget(self.answer, 1)

            self.timer = QTimer(self)
            self.timer.setInterval(50)
            self.timer.timeout.connect(self._finish)
            self.inspect.clicked.connect(self._inspect)
            self.run_id.returnPressed.connect(self._inspect)
            self.run_id.textChanged.connect(self._clear)
            self.open_web.clicked.connect(self._open_web)
            self._clear()

        def _clear(self) -> None:
            self.run = None
            self.stages.clear()
            self.answer.clear()
            self.answer.hide()
            self.answer_label.hide()
            self.open_web.setEnabled(False)
            self.inspect.setEnabled(bool(self.run_id.text().strip()))
            self.notice.setText("Enter a run ID from the Home workbench.")

        def _inspect(self) -> None:
            if self.timer.isActive() or not self.inspect.isEnabled():
                return
            run_id = self.run_id.text().strip()
            self._clear()
            self.notice.setText("Reading Home research…")
            self.run_id.setEnabled(False)
            self.inspect.setEnabled(False)

            def worker() -> None:
                try:
                    results.put((read(run_id), ""))
                except NativeSettingsError as error:
                    results.put((None, error.code))
                except Exception:
                    results.put((None, "unavailable"))

            threading.Thread(target=worker, name="potbot-checked-research", daemon=True).start()
            self.timer.start()

        def _finish(self) -> None:
            try:
                run, error = results.get_nowait()
            except Empty:
                return
            self.timer.stop()
            self.run_id.setEnabled(True)
            self.inspect.setEnabled(True)
            if run is None:
                self.notice.setText(
                    errors.get(error, "Home is unavailable. Inspect the run again to retry.")
                )
                return

            self.run = run
            self.open_web.setEnabled(True)
            summary = run.state.capitalize()
            if run.error_code:
                summary += " · " + run.error_code.replace("_", " ")
            if run.token_limit:
                summary += "\n" + TOKEN_LIMIT[run.token_limit]
            self.notice.setText(summary)
            labels = ("Generate hypotheses", "Critique hypotheses", "Synthesize answer")
            for i, (label, stage) in enumerate(zip(labels, run.stages, strict=True)):
                status = (
                    "Completed"
                    if stage.receipt
                    else run.state.capitalize()
                    if i == run.stage_index
                    else "Pending"
                )
                item = QTreeWidgetItem(self.stages, [label, status, stage.model])
                if stage.reason:
                    QTreeWidgetItem(item, ["Selection reason", "", SELECTION_REASONS[stage.reason]])
                for model, availability in stage.candidates:
                    QTreeWidgetItem(
                        item,
                        ["Alternative model", availability.replace("_", " ").capitalize(), model],
                    )
                if stage.receipt:
                    for caption, value in zip(
                        ("Decision", "Output SHA-256"), stage.receipt, strict=True
                    ):
                        receipt = QTreeWidgetItem(item, [caption, "", value])
                        receipt.setToolTip(2, value)
                if stage.candidates:
                    item.setExpanded(True)
            if run.answer is not None and run.assessment is not None:
                self.answer_label.setText(ASSESSMENTS[run.assessment])
                self.answer.setPlainText(run.answer)
                self.answer_label.show()
                self.answer.show()

        def _open_web(self) -> None:
            if self.run is not None:
                QDesktopServices.openUrl(QUrl(self.run.workbench_url))

        def closeEvent(self, event: Any) -> None:
            self.timer.stop()
            super().closeEvent(event)

    return CheckedResearchWidget()
