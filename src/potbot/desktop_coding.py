"""Native Home coding pane. Only the configured local workspace may be addressed."""

from __future__ import annotations

import json
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID, uuid4

from potbot.api.workbench_transport import workbench_request
from potbot.desktop_settings_client import NativeSettingsClient, _json, load_native_clients
from potbot.domain.errors import ScopeDeniedError

Row = dict[str, Any]


def request_coding(
    action: str,
    payload: Row,
    expected: tuple[str, str] | None,
    *,
    client: NativeSettingsClient | None = None,
) -> Row:
    if client is None:
        from potbot.service import ServiceConfig, config_path

        config = ServiceConfig.load(config_path())
        client = next(
            x
            for x in load_native_clients()
            if x.connection.workspace_id == config.workspace_id
            and x.connection.principal_id == config.principal_id
        )
    connection = client.connection
    owner = (connection.workspace_id, connection.principal_id)
    if not owner[1] or (expected != owner and action != "catalog"):
        raise ScopeDeniedError("Reopen Coding in the active workspace")
    headers = {
        "Authorization": "Bearer " + connection.token,
        "X-Potbot-Workspace": owner[0],
        "X-Potbot-Expected-Principal": owner[1],
        "Accept": "application/json",
    }
    path = connection.base + "/v1/ui/coding"
    body = None
    if action == "inspect":
        path += "/runs/" + str(UUID(payload["run"]))
    elif action != "catalog":
        if action not in {"preflight", "start", "resume", "pause", "answer", "cancel"}:
            raise ScopeDeniedError("Unknown coding action")
        path += "/" + action
        headers.update({"Origin": connection.origin, "Content-Type": "application/json"})
        body = json.dumps({**payload, "confirm": True}).encode()
    status, raw = workbench_request(
        client.transport, "GET" if body is None else "POST", path, headers, body
    )
    if status != 200:
        if status == 503 and action == "preflight":
            try:
                failure = _json(raw)
                reason = failure["error"]["reason_code"]
            except (TypeError, ValueError, KeyError):
                reason = None
            if reason in ("runner_assignment_missing", "runner_assignment_invalid"):
                raise ScopeDeniedError("Configure an explicit verified Linux coding runner.")
            if reason == "runner_workspace_mount_unavailable":
                raise ScopeDeniedError(
                    "The coding runner cannot read the registered workspace mount."
                )
        raise ScopeDeniedError("Home declined this coding request")
    value = _json(raw)
    if (
        not isinstance(value, dict)
        or value.get("schema") != "potbot-coding/v1"
        or (value.get("workspace"), value.get("principal")) != owner
        or (action not in {"catalog", "preflight"} and value.get("id") != payload.get("run"))
    ):
        raise ScopeDeniedError("Coding response belongs to another workspace or run")
    return value


def review_text(value: Row) -> str:
    result = value["result"]
    binding = value["binding"]
    tokens = sum(x["input_tokens"] + x["output_tokens"] for x in result.get("usage", []))
    verified = value["stage"] == "review" and value["jobState"] == "succeeded"
    rows = [
        binding["goal"],
        binding["acceptance"],
        f"{binding['model']} · {binding['routing']}",
        binding["revision"][:12]
        + " · "
        + ("Tracked edits" if binding["tracked"] else "Last commit"),
        f"{tokens} tokens · {result.get('elapsed_ms', 0) / 1000:.1f} s · local CPU",
        " → ".join(
            [e.get("tool") or e["stage"] for e in value["events"] if e["stage"] != "settled"][-8:]
        ),
        *[
            f"{key.title()} · {report['check']} · {'Passed' if report['passed'] else 'Failed'}"
            for key in ("baseline", "candidate")
            if key == "baseline" or result.get("diff")
            for report in result.get("reports" if key == "candidate" else key, [])
        ],
    ]
    if result.get("question"):
        rows.extend(["", result["question"]])
    if result.get("diff"):
        rows.extend(
            [
                "",
                "Checks passed · ready for review" if verified else "Unverified candidate",
                result["diff"],
            ]
        )
    for group, label in (("baseline", "Baseline"), ("reports", "Candidate")):
        if group == "reports" and not result.get("diff"):
            continue
        for r in result.get(group, []):
            rows.extend(
                [
                    f"{label} · {r['check']} · {'Passed' if r['passed'] else 'Failed'} · exit {r['exit']}",
                    ("Last part of output\n" if r.get("truncated") else "") + r["output"],
                ]
            )
    return "\n".join(rows)


def create_coding_widget(parent: Any = None) -> Any:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )

    class Coding(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="home-coding")
            self.pending: Future[Row] | None = None
            self.owner: tuple[str, str] | None = None
            self.run: Row = {}
            self.preview: Row = {}
            self.key = ""
            self.action = ""
            self.has_models = False
            self.runner_blocked = False
            layout = QVBoxLayout(self)
            self.status = QLabel("Coding uses an isolated candidate in this workspace.")
            self.status.setWordWrap(True)
            layout.addWidget(self.status)
            row = QHBoxLayout()
            self.history = QComboBox()
            self.history.setAccessibleName("Saved coding runs")
            self.history.activated.connect(self.select)
            row.addWidget(self.history, 1)
            refresh = QPushButton("Refresh")
            refresh.clicked.connect(lambda: self.send("catalog"))
            row.addWidget(refresh)
            layout.addLayout(row)
            self.form = QWidget()
            fields = QVBoxLayout(self.form)
            self.repo = QComboBox()
            self.repo.setAccessibleName("Repository")
            self.tracked = QCheckBox("Include tracked edits instead of last commit")
            self.repo.currentIndexChanged.connect(self.reset)
            self.tracked.toggled.connect(self.reset)
            self.inspect = QPushButton("Inspect revision")
            self.inspect.clicked.connect(
                lambda: self.send(
                    "preflight",
                    repository=self.repo.currentData(),
                    tracked=self.tracked.isChecked(),
                )
            )
            self.goal = QLineEdit()
            self.goal.setPlaceholderText("Task")
            self.goal.setMaxLength(600)
            self.acceptance = QLineEdit()
            self.acceptance.setPlaceholderText("Acceptance criteria")
            self.acceptance.setMaxLength(400)
            self.model = QComboBox()
            self.model.setAccessibleName("Local model")
            self.tests = QCheckBox("unittest")
            self.tests.setChecked(True)
            self.syntax = QCheckBox("syntax")
            self.start = QPushButton("Apply and check in candidate")
            self.start.clicked.connect(self.begin)
            for field in (
                self.repo,
                self.tracked,
                self.inspect,
                self.goal,
                self.acceptance,
                self.model,
                self.tests,
                self.syntax,
                self.start,
            ):
                fields.addWidget(field)
            layout.addWidget(self.form)
            self.review = QPlainTextEdit()
            self.review.setReadOnly(True)
            self.review.setAccessibleName("Revision and verification evidence")
            layout.addWidget(self.review, 1)
            self.answer = QLineEdit()
            self.answer.setMaxLength(400)
            self.answer.setPlaceholderText("Answer the pending question")
            layout.addWidget(self.answer)
            controls = QHBoxLayout()
            self.buttons = {}
            for name in ("Pause", "Resume", "Cancel", "Export"):
                button = QPushButton(name)
                button.clicked.connect(lambda checked=False, n=name: self.control(n))
                controls.addWidget(button)
                self.buttons[name] = button
            layout.addLayout(controls)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.timer.start(250)
            self.delay = 0
            self.update_controls()

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            if not self.owner:
                self.send("catalog")

        def reset(self) -> None:
            self.preview = {}
            self.key = ""
            self.review.clear()
            self.start.setEnabled(False)

        def select(self, index: int) -> None:
            self.run = {}
            self.reset()
            self.answer.clear()
            if index > 0:
                self.send("inspect", run=self.history.itemData(index))
            self.update_controls()

        def begin(self) -> None:
            if not self.preview:
                return
            self.key = self.key or str(uuid4())
            data = {k: self.preview[k] for k in ("revision", "digest", "repository", "tracked")}
            self.send(
                "start",
                **data,
                run=self.key,
                model=self.model.currentData(),
                goal=self.goal.text(),
                acceptance=self.acceptance.text(),
                checks=[x.text() for x in (self.tests, self.syntax) if x.isChecked()],
            )

        def control(self, name: str) -> None:
            if not self.run:
                return
            if name == "Export":
                path, _ = QFileDialog.getSaveFileName(
                    self, "Export candidate diff", self.run["id"] + ".patch", "Patch (*.patch)"
                )
                if path:
                    try:
                        with open(path, "xb") as output:
                            output.write(self.run["result"]["diff"].encode())
                    except OSError:
                        self.status.setText("Choose a new writable file for the patch.")
                return
            params = {"run": self.run["id"], "job": self.run["job"]}
            if name == "Resume" and self.run["stage"] == "question":
                self.send("answer", **params, answer=self.answer.text())
            else:
                self.send(name.lower(), **params)

        def send(self, action: str, **payload: Any) -> None:
            if self.pending is not None:
                return
            self.action = action
            self.pending = self.pool.submit(request_coding, action, payload, self.owner)
            self.update_controls()

        def tick(self) -> None:
            if self.pending is not None and self.pending.done():
                future, self.pending = self.pending, None
                try:
                    value = future.result()
                    if self.action == "catalog":
                        self.run = {}
                        self.reset()
                        self.owner = (value["workspace"], value["principal"])
                        self.history.clear()
                        self.history.addItem("New task")
                        for item in value["history"]:
                            self.history.addItem(item["goal"][:64], item["id"])
                        self.repo.clear()
                        for repo in value["repositories"]:
                            self.repo.addItem(repo["name"], repo["id"])
                        self.model.clear()
                        self.model.addItem("Automatic", "auto")
                        self.has_models = bool(value["models"])
                        self.runner_blocked = value.get("runner", {}).get("blocked") is True
                        for model in value["models"]:
                            self.model.addItem(model, model)
                        self.status.setText(
                            "Configure an explicit verified Linux coding runner."
                            if self.runner_blocked
                            else "Inspect a repository to begin."
                            if self.repo.count() and self.has_models
                            else "Requires a registered workspace repository and a qualified coding model."
                        )
                    elif self.action == "preflight":
                        self.preview = value
                        self.review.setPlainText(
                            value["revision"]
                            + "\n"
                            + ("\n".join(value["dirty"]) or "Clean working tree")
                            + "\nEditable files · "
                            + ", ".join(value["editable"])
                        )
                        self.status.setText("Only the isolated candidate can change.")
                    else:
                        self.run = value
                        if self.action == "start":
                            self.history.insertItem(1, value["binding"]["goal"][:64], value["id"])
                            self.history.setCurrentIndex(1)
                            self.key = ""
                        self.status.setText(
                            " · ".join(
                                filter(
                                    None, [value["jobState"], value["stage"], value.get("error")]
                                )
                            )
                        )
                        self.review.setPlainText(review_text(value))
                except Exception:
                    self.status.setText(
                        "No confirmed response. Refresh saved runs before retrying."
                    )
                self.delay = 10
                self.update_controls()
            elif (
                not self.pending
                and self.isVisible()
                and self.run.get("jobState") in {"queued", "running", "cancelling"}
            ):
                self.delay -= 1
                if self.delay <= 0:
                    self.send("inspect", run=self.run["id"])

        def update_controls(self) -> None:
            busy = self.pending is not None
            self.history.setEnabled(not busy)
            self.form.setVisible(not self.run)
            self.form.setEnabled(not busy)
            self.inspect.setEnabled(bool(self.repo.count()) and not self.runner_blocked)
            self.start.setEnabled(bool(self.preview) and self.has_models)
            active = self.run.get("jobState") in {"queued", "running", "cancelling"}
            waiting = self.run.get("jobState") == "succeeded" and self.run.get("stage") in {
                "paused",
                "question",
            }
            self.answer.setVisible(waiting and self.run.get("stage") == "question")
            self.buttons["Pause"].setEnabled(
                not busy and active and not self.run.get("pauseRequested")
            )
            recoverable = self.run.get("recoverable") is True
            self.buttons["Resume"].setText("Reconcile edit" if recoverable else "Resume")
            self.buttons["Resume"].setEnabled(not busy and (waiting or recoverable))
            self.buttons["Cancel"].setEnabled(not busy and (active or waiting))
            self.buttons["Export"].setEnabled(bool(self.run.get("result", {}).get("diff")))

        def closeEvent(self, event: Any) -> None:
            self.timer.stop()
            self.pool.shutdown(wait=False, cancel_futures=True)
            super().closeEvent(event)

    return Coding()
