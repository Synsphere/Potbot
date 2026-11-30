"""Native Machine / Workspace / Review workbench over the shared planning API."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.desktop_provisioning_state import (
    PlanningJournal,
    ProvisioningJournal,
    expected_preview,
    imported_observation,
)
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import DomainError
from potbot.domain.remote_provisioning import TERMINAL, inspection_for_prepare
from potbot.domain.remote_workspaces import RemoteNode
from potbot.domain.serialization import content_hash
from potbot.tools.remote_planning import public_uuid

GATES = {
    "independently_verified_ssh_registration": "Verify the SSH registration through an independent channel.",
    "authenticated_fresh_remote_host_inspection": "Inspect this machine over authenticated SSH; imported facts are planning inputs.",
    "verified_release_signatures_and_installed_bytes": "Verify release signatures and the installed software bytes.",
    "released_native_syn_host_role_and_custody": "Qualify the native Syn host role and protected key custody.",
    "released_syn_remote_transport_and_fresh_challenge": "Qualify the remote transport with a fresh authenticated challenge.",
    "reviewed_privileged_apply_not_implemented": "Bootstrap Prepare requires its separate confirmed native request and verified offline release material.",
}
BLOCKERS = {
    "initial_backend_requires_ubuntu_24_04_x86_64": "Ubuntu 24.04 on x86-64 is required.",
    "python_3_12_or_later_required": "Python 3.12 or later is required.",
    "running_systemd_required": "A running systemd service manager is required.",
    "insufficient_installation_disk": "Available installation storage is below the selected floor.",
    "native_boot_identity_unavailable": "A native boot identity is required.",
}


def create_provisioning_dialog(
    parent: Any,
    client: NativeSettingsClient,
    principal: str,
    *,
    journal: PlanningJournal,
) -> Any:
    from PySide6.QtCore import (
        QIODevice,
        QObject,
        QRunnable,
        QSaveFile,
        Qt,
        QThreadPool,
        QTimer,
        Signal,
        Slot,
    )
    from PySide6.QtWidgets import (
        QCheckBox,
        QComboBox,
        QDialog,
        QFileDialog,
        QFormLayout,
        QGridLayout,
        QGroupBox,
        QHBoxLayout,
        QHeaderView,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QScrollArea,
        QSpinBox,
        QStackedWidget,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    class Completion(QObject):  # type: ignore[misc, unused-ignore]
        done = Signal(object)

    class Task(QRunnable):  # type: ignore[misc, unused-ignore]
        def __init__(self, work: Callable[[], Any]) -> None:
            super().__init__()
            self.completion = Completion()
            self.work = work

        def run(self) -> None:
            value, error = None, None
            try:
                value = self.work()
            except NativeSettingsError as failure:
                error = failure.code
            except Exception:
                error = "unavailable"
            self.completion.done.emit((value, error))

    class ProvisioningDialog(QDialog):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.setObjectName("remoteProvisioningWorkbench")
            self.setWindowTitle("Set up a remote workspace")
            self.resize(1120, 840)
            self.setMinimumSize(760, 540)
            self._busy = self._invalidated = self._pending_close = False
            self._connection_busy = self._use_busy = False
            self._jobs: dict[int, Task] = {}
            self._serial = 0
            self._kind = ""
            self._input: dict[str, Any] | None = None
            self._preview: dict[str, Any] | None = None
            self._facts: dict[str, Any] | None = None
            self._node_id, self._target_id = str(uuid4()), str(uuid4())
            self._saved: list[dict[str, Any]] = []
            self._remote_saved: list[dict[str, Any]] = []
            self._remote_review: dict[str, Any] | None = None
            self._progress: dict[str, Any] | None = None
            self._inspection: dict[str, Any] | None = None
            self._source: dict[str, Any] | None = None
            self.remote_journal = ProvisioningJournal(
                journal.storage.directory.with_name("remote-preparation")
            )
            self.poll_timer = QTimer(self)
            self.poll_timer.setInterval(1500)
            self.poll_timer.timeout.connect(self._refresh_remote)
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            layout = QVBoxLayout(self)
            title = self.label("Set up a remote workspace")
            title.setObjectName("settingsHeading")
            layout.addWidget(title)
            layout.addWidget(
                self.label("Planning for " + client.connection.name + ". Home stays active.")
            )
            steps = QHBoxLayout()
            self.step_buttons = []
            for index, name in enumerate(
                ("Machine", "Workspace", "Review", "Prepare", "Connect", "Use")
            ):
                button = QPushButton(str(index + 1) + ". " + name)
                button.setEnabled(False)
                button.setToolTip(
                    "Connect and Use require native Syn enrollment and transport qualification."
                    if index > 3
                    else name
                )
                steps.addWidget(button)
                self.step_buttons.append(button)
            layout.addLayout(steps)
            recovery = QHBoxLayout()
            self.saved = QComboBox()
            self.saved.setObjectName("remoteSavedReviews")
            self.saved.setAccessibleName("Saved local planning reviews")
            self.resume = QPushButton("Resume selected review")
            self.resume.clicked.connect(self._resume)
            recovery.addWidget(self.saved, 1)
            recovery.addWidget(self.resume)
            layout.addLayout(recovery)
            remote_recovery = QHBoxLayout()
            self.remote_saved = QComboBox()
            self.remote_saved.setAccessibleName("Retained SSH and preparation requests")
            self.restore_request = QPushButton("Open retained request")
            self.restore_request.clicked.connect(self._restore_remote)
            remote_recovery.addWidget(self.remote_saved, 1)
            remote_recovery.addWidget(self.restore_request)
            layout.addLayout(remote_recovery)
            self.machine_context = self.label(
                "Choose a machine; remote identity has not been authenticated."
            )
            layout.addWidget(self.machine_context)
            self.notice = self.label(
                "Review public selections first. SSH inspection and preparation each require an explicit request."
            )
            self.notice.setObjectName("settingsNotice")
            layout.addWidget(self.notice)
            self.pages = QStackedWidget()
            layout.addWidget(self.pages, 1)

            machine, form = self.page()
            self.fields: dict[str, Any] = {}
            for key, label, maximum in (
                ("hostname", "SSH address", 253),
                ("username", "SSH login user", 32),
                ("ssh_public_key", "Public Ed25519 host key", 100),
                ("ssh_fingerprint", "Expected SHA-256 fingerprint from an independent channel", 60),
            ):
                field = self.line(key, label, maximum)
                self.fields[key] = field
                form.addRow(label, field)
            self.port = QSpinBox()
            self.port.setRange(1, 65535)
            self.port.setValue(22)
            self.port.setAccessibleName("SSH port")
            self.port.valueChanged.connect(self._edited)
            form.insertRow(1, "SSH port", self.port)
            self.credential = self.line(
                "credentialReference", "Node-bound credential reference", 120
            )
            self.credential.setReadOnly(True)
            form.addRow("Protected credential reference", self.credential)
            form.addRow(
                self.label(
                    "Bind an existing SSH identity to this reference with the native bind-ssh command. Export the public SSH selection below; private keys stay in native custody."
                )
            )
            self.identity_notice = self.label(
                "Host identity has not been authenticated. Matching a supplied key and pin does not contact the machine."
            )
            form.addRow(self.identity_notice)
            self.inspect_button = QPushButton("Inspect host over authenticated SSH")
            self.inspect_button.setObjectName("remoteInspectSSH")
            self.inspect_button.clicked.connect(self._inspect_remote)
            form.addRow(self.inspect_button)
            self.export_ssh = QPushButton("Export public SSH selection…")
            self.export_ssh.clicked.connect(self._export_ssh)
            form.addRow(self.export_ssh)
            self.pages.addWidget(machine)

            workspace, form = self.page()
            self.target_identity = self.label("")
            form.addRow("Draft workspace identity", self.target_identity)
            self.root = self.line("projectRoot", "Native Linux project root", 4096)
            form.addRow("Native project root", self.root)
            self.minimum = self.line(
                "minimumDisk", "Minimum installation bytes excluding model weights", 18
            )
            self.minimum.setText("1073741824")
            form.addRow("Minimum installation bytes", self.minimum)
            form.addRow(
                self.label(
                    "The workspace runs on the base OS under a dedicated account. Model weights and framework caches belong in its models/ directory. No model, driver or application downloads are selected by this slice."
                )
            )
            self.import_facts = QPushButton("Import host probe JSON…")
            self.import_facts.setObjectName("remoteImportFacts")
            self.import_facts.clicked.connect(self._choose_facts)
            form.addRow(self.import_facts)
            self.facts = self.label(
                "No host facts imported. Run potbot remote-workspace probe on the intended host and transfer its public JSON receipt."
            )
            form.addRow(self.facts)
            self.inspect_workspace = QPushButton("Inspect selected host over authenticated SSH")
            self.inspect_workspace.clicked.connect(self._inspect_remote)
            form.addRow(self.inspect_workspace)
            self.releases: dict[str, dict[str, Any]] = {}
            for component, title in (
                ("syn", "Syn release"),
                ("potbot-runner", "Minimal Potbot runner release"),
            ):
                group = QGroupBox(title)
                pins = QFormLayout(group)
                fields = {}
                for key, label, maximum in (
                    ("version", "Exact version", 80),
                    ("payload_sha256", "Payload SHA-256", 64),
                    ("manifest_sha256", "Manifest SHA-256", 64),
                    ("signer_root_sha256", "Signer-root SHA-256", 64),
                ):
                    fields[key] = self.line(component + key, title + " " + label, maximum)
                    pins.addRow(label, fields[key])
                self.releases[component] = fields
                form.addRow(group)
            form.addRow(
                self.label(
                    "Release pins are selections for review. Signatures and installed bytes have not been verified."
                )
            )
            self.pages.addWidget(workspace)

            review = QWidget()
            review_layout = QVBoxLayout(review)
            self.compatibility = self.label("")
            review_layout.addWidget(self.compatibility)
            self.fingerprint = self.line(
                "manifestFingerprint", "Exact reviewed manifest SHA-256", 64
            )
            self.fingerprint.setReadOnly(True)
            review_layout.addWidget(self.fingerprint)
            self.resources = QTreeWidget()
            self.resources.setObjectName("remotePlanResources")
            self.resources.setHeaderLabels(["Resource", "Proposed value", "Evidence state"])
            self.resources.setRootIsDecorated(False)
            self.resources.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            self.resources.header().setStretchLastSection(True)
            review_layout.addWidget(self.resources, 2)
            self.gates = QPlainTextEdit()
            self.gates.setReadOnly(True)
            self.gates.setAccessibleName("Remaining preparation and connection requirements")
            review_layout.addWidget(self.gates, 1)
            self.pages.addWidget(review)
            prepare, form = self.page()
            self.prepare_summary = self.label(
                "Prepare installs the reviewed accounts, directories and independently signed offline wheel bundles. Native Syn enrollment and service activation follow in a later stage."
            )
            form.addRow(self.prepare_summary)
            self.prepare_confirm = QCheckBox(
                "I approve the exact manifest and privileged changes shown in Review"
            )
            self.prepare_confirm.setObjectName("remoteConfirmPrepare")
            self.prepare_confirm.toggled.connect(self._controls)
            form.addRow(self.prepare_confirm)
            self.prepare_button = QPushButton("Prepare reviewed workspace")
            self.prepare_button.setObjectName("remotePrepare")
            self.prepare_button.clicked.connect(self._prepare_remote)
            form.addRow(self.prepare_button)
            self.progress_text = QPlainTextEdit()
            self.progress_text.setReadOnly(True)
            self.progress_text.setAccessibleName("Native preparation progress and original attempt")
            self.progress_text.setMinimumHeight(220)
            form.addRow(self.progress_text)
            progress_actions = QHBoxLayout()
            self.refresh_request = QPushButton("Refresh status")
            self.refresh_request.clicked.connect(self._refresh_remote)
            self.retry_request = QPushButton("Resubmit same request")
            self.retry_request.clicked.connect(self._resubmit_remote)
            self.reconcile_request = QPushButton("Reconcile original attempt")
            self.reconcile_request.clicked.connect(lambda: self._recover_remote("reconcile"))
            self.resume_request = QPushButton("Resume original checkpoint")
            self.resume_request.clicked.connect(lambda: self._recover_remote("resume"))
            for button in (
                self.refresh_request,
                self.retry_request,
                self.reconcile_request,
                self.resume_request,
            ):
                progress_actions.addWidget(button)
            form.addRow(progress_actions)
            form.addRow(
                self.label(
                    "Bootstrap preparation does not qualify tools, models or application windows. Continue to Connect to enroll and qualify the native Syn route."
                )
            )
            self.pages.addWidget(prepare)
            self.step_buttons[3].clicked.connect(lambda: self._step(3))
            from potbot.desktop_remote_connections import create_connection_panel
            from potbot.desktop_remote_use import create_remote_use_panel

            self.connection_panel = create_connection_panel(
                self,
                client,
                principal,
                directory=journal.storage.directory.with_name("remote-connections"),
            )
            self.use_panel = create_remote_use_panel(
                self,
                client,
                principal,
                directory=journal.storage.directory.with_name("remote-runs"),
            )
            self.connection_panel.readinessChanged.connect(self._connection_changed)
            self.connection_panel.busyChanged.connect(
                lambda busy: self._child_busy("connection", busy)
            )
            self.use_panel.busyChanged.connect(lambda busy: self._child_busy("use", busy))
            self.pages.addWidget(self.connection_panel)
            self.pages.addWidget(self.use_panel)
            self.step_buttons[4].clicked.connect(lambda: self._step(4))
            self.step_buttons[5].clicked.connect(lambda: self._step(5))
            actions = QGridLayout()
            self.back = QPushButton("Back")
            self.back.clicked.connect(lambda: self._step(max(0, self.pages.currentIndex() - 1)))
            self.next = QPushButton("Continue to workspace")
            self.next.setObjectName("remoteContinue")
            self.next.clicked.connect(self._next)
            self.save = QPushButton("Save reviewed plan locally")
            self.save.setObjectName("remoteSaveReview")
            self.save.clicked.connect(self._save)
            self.export = QPushButton("Export planning input…")
            self.export.clicked.connect(self._export)
            self.close_button = QPushButton("Return to Home")
            self.close_button.clicked.connect(self.reject)
            for button, row, column in (
                (self.back, 0, 0),
                (self.next, 0, 1),
                (self.close_button, 0, 2),
                (self.save, 1, 0),
                (self.export, 1, 1),
            ):
                actions.addWidget(button, row, column)
            layout.addLayout(actions)
            self._identities()
            self._step(0)
            QTimer.singleShot(
                0,
                lambda: self._start("load", self._load_local),
            )

        @staticmethod
        def label(text: str) -> Any:
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setText(text)
            return label

        @staticmethod
        def page() -> tuple[Any, Any]:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            body = QWidget()
            form = QFormLayout(body)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            scroll.setWidget(body)
            return scroll, form

        def line(self, name: str, label: str, maximum: int) -> Any:
            line = QLineEdit()
            line.setObjectName("remote_" + name)
            line.setAccessibleName(label)
            line.setMaxLength(maximum)
            line.textEdited.connect(self._edited)
            return line

        def _identities(self) -> None:
            self.credential.setText("secret://remote-nodes/" + self._node_id + "/ssh")
            self.target_identity.setText(
                self._target_id + " · draft only; no workspace or membership is created"
            )
            if not self.root.text():
                self.root.setText("/srv/potbot/workspaces/" + self._target_id)

        def _edited(self, *_args: Any) -> None:
            self._input = self._preview = None
            self.fingerprint.clear()
            self.resources.clear()
            self.gates.clear()
            self.prepare_confirm.setChecked(False)
            if hasattr(self, "connection_panel"):
                self.connection_panel.clear_preparation()
                self.use_panel.set_connection(None)
            self.notice.setText(
                "Selections changed. Generate a fresh backend review before saving or exporting."
            )
            self._controls()

        def _registration(self) -> dict[str, Any]:
            return RemoteNode(
                public_uuid(self._node_id),
                public_uuid(client.connection.workspace_id),
                public_uuid(principal),
                self.fields["hostname"].text(),
                self.port.value(),
                self.fields["username"].text(),
                self.fields["ssh_public_key"].text(),
                self.fields["ssh_fingerprint"].text(),
                self.credential.text(),
            ).to_dict()

        def _next(self) -> None:
            if self._busy or self._connection_busy or self._use_busy or self._invalidated:
                return
            if (
                self.pages.currentIndex() == 3
                and self._progress
                and self._progress["state"] == "prepared"
            ):
                self._step(4)
                return
            if (
                self.pages.currentIndex() == 4
                and self.connection_panel.progress
                and self.connection_panel.progress["state"] == "connected"
            ):
                self._step(5)
                return
            if (
                self.pages.currentIndex() == 3
                and self._progress
                and self._progress["state"] == "inspected"
            ):
                self._step(1)
                return
            if self.pages.currentIndex() == 2 and self._can_prepare():
                self._step(3)
                return
            try:
                node = self._registration()
            except (DomainError, ValueError, TypeError):
                self.identity_notice.setText(
                    "Check the address, login user, canonical Ed25519 public key and independently obtained matching fingerprint."
                )
                return
            authenticated = self._inspection_matches()
            self.machine_context.setText(
                "Selected machine: "
                + node["username"]
                + "@"
                + node["hostname"]
                + ":"
                + str(node["port"])
                + (
                    " · authenticated SSH inspection"
                    if authenticated
                    else " · supplied key pin; no authenticated contact"
                )
            )
            if self.pages.currentIndex() == 0:
                self.identity_notice.setText(
                    "Authenticated SSH inspection retained for this registration and project root."
                    if authenticated
                    else "Supplied public key matches the expected pin. The host has not been contacted or authenticated."
                )
                self._step(1)
                return
            try:
                value = {
                    "node": node,
                    "target_workspace_id": self._target_id,
                    "project_root": self.root.text(),
                    "minimum_disk_bytes": int(self.minimum.text()),
                    "observation": self._facts,
                    "releases": [
                        {
                            "component": component,
                            **{key: field.text() for key, field in fields.items()},
                        }
                        for component, fields in self.releases.items()
                    ],
                }
                expected_preview(value, client.connection.workspace_id, principal)
            except (NativeSettingsError, ValueError):
                self.notice.setText(
                    "Import host facts and check the native path, installation bytes, exact release versions and all six SHA-256 pins."
                )
                return
            self._input = value
            self._start("preview", lambda: client.preview_remote(principal, value))

        def _step(self, index: int) -> None:
            self.pages.setCurrentIndex(index)
            for number, button in enumerate(self.step_buttons):
                button.setText(
                    ("● " if number == index else "")
                    + str(number + 1)
                    + ". "
                    + ("Machine", "Workspace", "Review", "Prepare", "Connect", "Use")[number]
                )
            self._controls()

        def set_observation(self, path: Path) -> None:
            self._facts = imported_observation(path)
            self._inspection = None
            self.facts.setText(
                "Imported host facts; no authenticated contact: "
                + ", ".join(
                    str(self._facts[key])
                    for key in ("system", "os_id", "os_version", "architecture", "python_version")
                )
                + ". Available installation bytes: "
                + str(self._facts["available_disk_bytes"])
            )
            self._edited()

        def _choose_facts(self) -> None:
            path, _filter = QFileDialog.getOpenFileName(
                self, "Import public host probe JSON", "", "JSON (*.json)"
            )
            if path:
                try:
                    self.set_observation(Path(path))
                except NativeSettingsError:
                    self.notice.setText(
                        "The bounded public host receipt is invalid or unavailable. Existing facts were retained."
                    )

        def _start(self, kind: str, work: Callable[[], Any]) -> None:
            if self._busy or self._invalidated:
                return
            self._busy, self._kind = True, kind
            self._serial += 1
            task = Task(work)
            self._jobs[self._serial] = task
            task.completion.done.connect(self._finished)
            self._controls()
            self.pool.start(task)

        @Slot(object)  # type: ignore[untyped-decorator, unused-ignore]
        def _finished(self, payload: Any) -> None:
            self._jobs.clear()
            self._busy = False
            value, error = payload
            if self._invalidated or self._pending_close:
                self.reject()
                return
            if error:
                self.notice.setText(
                    str(NativeSettingsError(error))
                    + " Your selections remain. Retry only when ready."
                )
            elif self._kind == "preview":
                self._preview = value
                self._render()
                self._step(2)
            elif self._kind == "save":
                self.notice.setText(
                    "Exact review saved locally. No node is registered or prepared; no remote request will run when it is resumed."
                )
                self._start("load", self._load_local)
            elif self._kind == "load":
                self._saved = value["planning"]
                self.saved.clear()
                for row in self._saved:
                    self.saved.addItem(
                        row["input"]["node"]["hostname"] + " · " + row["manifestSha256"][:12]
                    )
                if not self._saved:
                    self.saved.addItem("No locally saved review for this workspace and principal")
                self._remote_saved = value["requests"]
                self._render_saved_requests()
            elif self._kind in {"remote_submit", "remote_refresh"}:
                self._show_progress(value)
            if error and self._kind.startswith("remote_"):
                self.poll_timer.stop()
                self.progress_text.setPlainText(
                    "The exact request could not be saved. No request was submitted."
                    if error == "journal"
                    else "No result confirmed. The original request is retained locally. Refresh status or explicitly resubmit the same request ID; no automatic POST is performed."
                )
            self._controls()

        def _render(self) -> None:
            assert self._preview
            plan = self._preview["plan"]
            manifest = plan["manifest"]
            self.fingerprint.setText(plan["manifest_sha256"])
            self.prepare_summary.setText(
                "Reviewed manifest SHA-256: "
                + plan["manifest_sha256"]
                + "\nPrepare creates the reviewed accounts, project/models directories and pinned offline package environments. Native Syn enrollment and service activation remain pending."
            )
            self.compatibility.setText(
                (
                    "Authenticated facts meet the initial platform checks. Review the exact changes before Prepare."
                    if self._inspection_matches()
                    else "Supplied facts meet the initial platform checks. Prepare remains unavailable."
                )
                if manifest["host_facts_compatible"]
                else "Supplied facts are incompatible: "
                + " ".join(BLOCKERS[item] for item in manifest["host_fact_blockers"] or [])
            )
            self.resources.clear()
            for name, value in (
                ("Machine", manifest["node"]["hostname"]),
                ("SSH login", manifest["node"]["username"] + ":" + str(manifest["node"]["port"])),
                ("Expected SSH fingerprint", manifest["node"]["ssh_fingerprint"]),
                ("Workspace", manifest["target_workspace_id"]),
                ("Native project root", manifest["project_root"]),
                ("Models and caches", manifest["models_root"]),
            ):
                self.resources.addTopLevelItem(QTreeWidgetItem([name, value, "Planned"]))
            for row in manifest["required_privilege_changes"]:
                self.resources.addTopLevelItem(
                    QTreeWidgetItem(
                        [
                            row["kind"].replace("_", " "),
                            str(row.get("name", row.get("path", row.get("node_id", "")))),
                            "Not applied",
                        ]
                    )
                )
            for release in manifest["releases"]:
                self.resources.addTopLevelItem(
                    QTreeWidgetItem(
                        [release["component"], release["version"], "Pinned; signatures not checked"]
                    )
                )
                for key, title in (
                    ("payload_sha256", "payload"),
                    ("manifest_sha256", "manifest"),
                    ("signer_root_sha256", "signer root"),
                ):
                    self.resources.addTopLevelItem(
                        QTreeWidgetItem(
                            [
                                release["component"] + " " + title,
                                release[key],
                                "Selected; unverified",
                            ]
                        )
                    )
            self.gates.setPlainText(
                "Tools: unavailable · Models: unavailable · Application windows: unavailable\n\n"
                + "\n".join("• " + GATES[item] for item in manifest["remaining_gates"])
            )
            self.notice.setText(
                "Backend review received. Supplied host facts do not prove machine identity, remote installation or runtime readiness."
            )

        def _save(self) -> None:
            if self._preview and self._input and not self._busy:
                value = json.loads(json.dumps(self._input))
                self._start(
                    "save", lambda: journal.save(client.connection.workspace_id, principal, value)
                )

        def _resume(self) -> None:
            if self._busy or not self._saved:
                return
            row = self._saved[self.saved.currentIndex()]
            value = json.loads(json.dumps(row["input"]))
            self._node_id, self._target_id = value["node"]["id"], value["target_workspace_id"]
            for key, field in self.fields.items():
                field.setText(value["node"][key])
            self.port.setValue(value["node"]["port"])
            self.root.setText(value["project_root"])
            self.minimum.setText(str(value.get("minimum_disk_bytes", 1_073_741_824)))
            self._facts = value["observation"]
            self.facts.setText(
                "Resumed supplied host facts. Import a new receipt if facts have changed; no fresh remote inspection has occurred."
            )
            for release in value["releases"]:
                for key, field in self.releases[release["component"]].items():
                    field.setText(release[key])
            self._identities()
            self._edited()
            self._inspection = None
            self._step(0)
            self.notice.setText(
                "Saved selections restored with the original identities. Generate a new backend review to continue; nothing was submitted automatically."
            )

        def export_input(self, path: Path) -> None:
            if not self._preview or not self._input or self._invalidated:
                raise NativeSettingsError("configuration")
            data = (
                json.dumps(self._input, indent=2, sort_keys=True, allow_nan=False) + "\n"
            ).encode()
            target = QSaveFile(str(path))
            if (
                not target.open(QIODevice.OpenModeFlag.WriteOnly)
                or target.write(data) != len(data)
                or not target.commit()
            ):
                raise NativeSettingsError("journal")

        def _export(self) -> None:
            path, _filter = QFileDialog.getSaveFileName(
                self,
                "Export public CLI planning input",
                "remote-workspace-plan.json",
                "JSON (*.json)",
            )
            if path:
                try:
                    self.export_input(Path(path))
                    self.notice.setText(
                        "Public planning input exported for potbot remote-workspace plan --input. No installation was performed."
                    )
                except NativeSettingsError:
                    self.notice.setText(
                        "The export could not be committed. The reviewed selections remain available."
                    )

        def _controls(self) -> None:
            enabled = (
                not self._busy
                and not self._connection_busy
                and not self._use_busy
                and not self._invalidated
            )
            self.pages.setEnabled(enabled)
            self.back.setEnabled(enabled and self.pages.currentIndex() > 0)
            self.next.setEnabled(
                enabled
                and (
                    self.pages.currentIndex() < 2
                    or self.pages.currentIndex() == 3
                    and self._progress is not None
                    and self._progress["state"] == "inspected"
                    or self.pages.currentIndex() == 3
                    and self._progress is not None
                    and self._progress["state"] == "prepared"
                    or self.pages.currentIndex() == 4
                    and self.connection_panel.progress is not None
                    and self.connection_panel.progress["state"] == "connected"
                    or self.pages.currentIndex() == 2
                    and self._can_prepare()
                )
            )
            self.next.setText(
                "Continue to workspace"
                if self.pages.currentIndex() == 0
                or self.pages.currentIndex() == 3
                and (not self._progress or self._progress["state"] != "prepared")
                else "Continue to Connect"
                if self.pages.currentIndex() == 3
                else "Use remote workspace"
                if self.pages.currentIndex() >= 4
                else "Review Prepare controls"
                if self.pages.currentIndex() == 2
                else "Generate backend review"
            )
            self.save.setEnabled(enabled and bool(self._preview))
            self.export.setEnabled(enabled and bool(self._preview))
            self.resume.setEnabled(enabled and bool(self._saved))
            self.saved.setEnabled(enabled)
            self.inspect_button.setEnabled(enabled and self._source is None)
            self.inspect_workspace.setEnabled(enabled and self._source is None)
            self.export_ssh.setEnabled(enabled)
            self.remote_saved.setEnabled(enabled)
            self.restore_request.setEnabled(enabled and bool(self._remote_saved))
            self.step_buttons[3].setEnabled(
                enabled and (self._can_prepare() or self._remote_review is not None)
            )
            self.step_buttons[4].setEnabled(
                enabled and self.connection_panel.preparation is not None
            )
            self.step_buttons[5].setEnabled(
                enabled
                and self.connection_panel.progress is not None
                and self.connection_panel.progress["state"] == "connected"
            )
            self.prepare_button.setEnabled(
                enabled and self.prepare_confirm.isChecked() and self._can_prepare()
            )
            self.refresh_request.setEnabled(enabled and self._remote_review is not None)
            self.retry_request.setEnabled(
                enabled and self._remote_review is not None and self._progress is None
            )
            recoverable = enabled and self._source is not None and self._progress is not None
            self.reconcile_request.setEnabled(recoverable)
            receipt = self._progress["receipt"] if self._progress else None
            self.resume_request.setEnabled(
                recoverable
                and self.prepare_confirm.isChecked()
                and receipt is not None
                and receipt.get("phase") != "prepared"
            )

        def _load_local(self) -> dict[str, Any]:
            return {
                "planning": journal.load(client.connection.workspace_id, principal),
                "requests": self.remote_journal.load(client.connection.workspace_id, principal),
            }

        def _render_saved_requests(self) -> None:
            self.remote_saved.clear()
            for row in self._remote_saved:
                self.remote_saved.addItem(row["action"] + " · " + row["requestId"])
            if not self._remote_saved:
                self.remote_saved.addItem("No retained SSH or preparation request")

        def _inspection_matches(self) -> bool:
            from potbot.domain.remote_provisioning import inspection, registration

            try:
                if not self._inspection:
                    return False
                receipt = self._inspection["receipt"]
                inspection(
                    receipt,
                    registration(self._registration()),
                    self.root.text(),
                    now=datetime.now(UTC),
                )
                return bool(self._facts == receipt["observation"])
            except Exception:
                return False

        def _can_prepare(self) -> bool:
            return bool(
                self._preview
                and self._input
                and self._preview["plan"]["manifest"]["host_facts_compatible"]
                and self._inspection_matches()
                and self._source is None
                and self._input["node"] == self._registration()
                and self._input["project_root"] == self.root.text()
                and self._input["minimum_disk_bytes"] == int(self.minimum.text() or "0")
                and self._input["releases"]
                == [
                    {"component": component, **{key: field.text() for key, field in fields.items()}}
                    for component, fields in self.releases.items()
                ]
            )

        def _submit_remote(self, value: dict[str, Any]) -> None:
            if self._busy or self._invalidated or self._pending_close:
                return
            self.poll_timer.stop()
            self._remote_review, self._progress = value, None
            if value["action"] == "prepare":
                self._source = value
            self._step(3)
            self.progress_text.setPlainText(
                "Retaining the exact confirmed request before submitting it…"
            )

            def work() -> dict[str, Any]:
                self.remote_journal.save(client.connection.workspace_id, principal, value)
                return client.remote_operation(principal, value, submit=True)

            if value not in self._remote_saved:
                self._remote_saved.insert(0, value)
                self._render_saved_requests()
            self._start("remote_submit", work)

        def _inspect_remote(self) -> None:
            if self._busy or self._invalidated or self._source:
                return
            try:
                from potbot.domain.remote_provisioning import review

                value = review(
                    {
                        "requestId": str(uuid4()),
                        "action": "inspect",
                        "confirm": True,
                        "input": {"node": self._registration(), "project_root": self.root.text()},
                    }
                )
            except Exception:
                self.notice.setText(
                    "Check the public host key, independent fingerprint, SSH login and native project root before inspection."
                )
                return
            self._submit_remote(value)

        def _prepare_remote(self) -> None:
            if self._busy or not self.prepare_confirm.isChecked() or not self._can_prepare():
                return
            assert self._input and self._preview and self._inspection
            value = {
                "requestId": str(uuid4()),
                "action": "prepare",
                "confirm": True,
                "input": json.loads(json.dumps(self._input)),
                "manifestSha256": self._preview["plan"]["manifest_sha256"],
                "inspectionRequestId": self._inspection["requestId"],
                "inspectionSha256": self._inspection["receiptSha256"],
            }
            inspection_for_prepare(
                value,
                self._inspection["receipt"],
                WorkspaceContext(
                    public_uuid(client.connection.workspace_id), public_uuid(principal)
                ),
                datetime.now(UTC),
            )
            self._submit_remote(value)

        def _refresh_remote(self) -> None:
            if self._busy or self._invalidated or not self._remote_review:
                return
            value = json.loads(json.dumps(self._remote_review))
            self._start("remote_refresh", lambda: client.remote_operation(principal, value))

        def _resubmit_remote(self) -> None:
            if not self._busy and self._remote_review and self._progress is None:
                self._submit_remote(self._remote_review)

        def _show_progress(self, value: dict[str, Any]) -> None:
            self._progress = value
            receipt = value["receipt"]
            lines = [
                "Request: " + value["requestId"],
                "State: " + value["state"],
                "Result: " + value["reason"].replace("_", " "),
            ]
            if receipt:
                if value["state"] == "inspected":
                    self._edited()
                    self._inspection = value
                    self._facts = receipt["observation"]
                    self.facts.setText(
                        "Authenticated SSH host facts: "
                        + ", ".join(
                            str(self._facts[key])
                            for key in ("os_id", "os_version", "architecture", "python_version")
                        )
                        + ". Expires: "
                        + receipt["expiresAt"]
                    )
                    self.identity_notice.setText(
                        "Pinned host key and native SSH identity authenticated; this does not qualify the Syn route."
                    )
                    lines.extend(
                        [
                            "Authenticated SSH: yes",
                            "Fresh until: " + receipt["expiresAt"],
                            "Continue to Workspace to select releases and generate the backend review.",
                        ]
                    )
                else:
                    lines.extend(
                        [
                            "Original attempt: " + receipt["attemptId"],
                            "Manifest SHA-256: " + receipt["manifestSha256"],
                            "Checkpoint: " + receipt["checkpointSha256"],
                            "Phase: " + receipt["phase"],
                        ]
                    )
            lines.append(
                "Syn enrollment, service activation, tools, models and application readiness remain unqualified."
            )
            self.progress_text.setPlainText("\n".join(lines))
            self.notice.setText(
                "Authenticated SSH inspection complete. Continue to Workspace."
                if value["state"] == "inspected"
                else "Bootstrap prepared; enrollment required."
                if value["state"] == "prepared"
                else "Native request " + value["state"].replace("_", " ") + "."
            )
            if value["state"] in TERMINAL:
                self.poll_timer.stop()
            else:
                self.poll_timer.start()
            if value["state"] == "prepared":
                self.connection_panel.set_preparation(value)

        def _connection_changed(self, value: dict[str, Any] | None) -> None:
            self.use_panel.set_connection(value)
            if value is None and self.pages.currentIndex() == 5:
                self._step(4)
            self._controls()

        def _child_busy(self, kind: str, busy: bool) -> None:
            if kind == "connection":
                self._connection_busy = busy
            else:
                self._use_busy = busy
            if (
                not self._busy
                and not self._connection_busy
                and not self._use_busy
                and (self._pending_close or self._invalidated)
            ):
                self.reject()
            else:
                self._controls()

        def _restore_remote(self) -> None:
            if self._busy or not self._remote_saved:
                return
            self.poll_timer.stop()
            value = self._remote_saved[self.remote_saved.currentIndex()]
            self._remote_review, self._progress = value, None
            self._source = (
                value
                if value["action"] == "prepare"
                else next(
                    (
                        row
                        for row in self._remote_saved
                        if row["requestId"] == value.get("sourceRequestId")
                    ),
                    None,
                )
            )
            selected = value if "input" in value else self._source
            if selected:
                node = selected["input"]["node"]
                self._node_id = node["id"]
                self._target_id = selected["input"].get("target_workspace_id", self._target_id)
                for key, field in self.fields.items():
                    field.setText(node[key])
                self.port.setValue(node["port"])
                self.root.setText(selected["input"]["project_root"])
                self._identities()
            self._inspection = None
            self._edited()
            if self._source:
                self._input = json.loads(json.dumps(self._source["input"]))
                self._preview = expected_preview(
                    self._input, client.connection.workspace_id, principal
                )
                self._facts = self._input["observation"]
                self._render()
            self._step(3)
            self.progress_text.setPlainText(
                "Original request restored: "
                + value["requestId"]
                + "\nRefresh status to reconcile the server receipt. Nothing was submitted automatically."
            )

        def _recover_remote(self, action: str) -> None:
            if self._busy or not self._source or not self._progress:
                return
            value = {
                "requestId": str(uuid4()),
                "action": action,
                "confirm": True,
                "sourceRequestId": self._source["requestId"],
                "sourceReviewSha256": content_hash(self._source),
            }
            if action == "resume":
                receipt = self._progress["receipt"]
                if (
                    not self.prepare_confirm.isChecked()
                    or not receipt
                    or receipt["phase"] == "prepared"
                ):
                    return
                value["checkpointSha256"] = receipt["checkpointSha256"]
            self._submit_remote(value)

        def export_ssh_input(self, path: Path) -> None:
            from potbot.domain.remote_provisioning import review

            value = review(
                {
                    "requestId": str(uuid4()),
                    "action": "inspect",
                    "confirm": True,
                    "input": {"node": self._registration(), "project_root": self.root.text()},
                }
            )["input"]
            target = QSaveFile(str(path))
            data = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
            if (
                not target.open(QIODevice.OpenModeFlag.WriteOnly)
                or target.write(data) != len(data)
                or not target.commit()
            ):
                raise NativeSettingsError("journal")

        def _export_ssh(self) -> None:
            path, _filter = QFileDialog.getSaveFileName(
                self, "Export public SSH selection", "remote-ssh.json", "JSON (*.json)"
            )
            if path:
                try:
                    self.export_ssh_input(Path(path))
                    self.notice.setText(
                        "Public SSH selection exported. Bind an existing identity using potbot remote-workspace bind-ssh --input <selection> --identity-file <native-key-path> --confirm, with the native service's credential profile."
                    )
                except Exception:
                    self.notice.setText(
                        "Check the public SSH selection and export destination. No SSH identity was changed."
                    )

        def invalidate_scope(self, *_args: Any) -> None:
            self.poll_timer.stop()
            self.connection_panel.invalidate_scope()
            self.use_panel.invalidate_scope()
            self._invalidated = True
            self._input = self._preview = None
            self.fingerprint.clear()
            self.resources.clear()
            self.gates.clear()
            self._controls()
            if not self._busy and not self._connection_busy and not self._use_busy:
                super().reject()

        def reject(self) -> None:
            self.poll_timer.stop()
            if self._busy or self._connection_busy or self._use_busy:
                self._pending_close = True
                self.notice.setText(
                    "Finishing the current bounded review operation before returning Home…"
                )
                return
            self._invalidated = True
            self.connection_panel.invalidate_scope()
            self.use_panel.invalidate_scope()
            super().reject()

        def closeEvent(self, event: Any) -> None:
            self.poll_timer.stop()
            if self._busy or self._connection_busy or self._use_busy:
                self.reject()
                event.ignore()
            else:
                self._invalidated = True
                self.connection_panel.invalidate_scope()
                self.use_panel.invalidate_scope()
                super().closeEvent(event)

    return ProvisioningDialog()
