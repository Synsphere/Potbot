"""Native Machine / Workspace / Review workbench over the shared planning API."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.desktop_provisioning_state import (
    PlanningJournal,
    expected_preview,
    imported_observation,
)
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError
from potbot.domain.errors import DomainError
from potbot.domain.remote_workspaces import RemoteNode
from potbot.tools.remote_planning import public_uuid

GATES = {
    "independently_verified_ssh_registration": "Verify the SSH registration through an independent channel.",
    "authenticated_fresh_remote_host_inspection": "Inspect this machine over authenticated SSH; imported facts are planning inputs.",
    "verified_release_signatures_and_installed_bytes": "Verify release signatures and the installed software bytes.",
    "released_native_syn_host_role_and_custody": "Qualify the native Syn host role and protected key custody.",
    "released_syn_remote_transport_and_fresh_challenge": "Qualify the remote transport with a fresh authenticated challenge.",
    "reviewed_privileged_apply_not_implemented": "Provide the reviewed native installer; Prepare is unavailable in this backend.",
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
            self._jobs: dict[int, Task] = {}
            self._serial = 0
            self._kind = ""
            self._input: dict[str, Any] | None = None
            self._preview: dict[str, Any] | None = None
            self._facts: dict[str, Any] | None = None
            self._node_id, self._target_id = str(uuid4()), str(uuid4())
            self._saved: list[dict[str, Any]] = []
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
                    "Prepare and connection require backend capabilities that are not available yet."
                    if index > 2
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
            self.machine_context = self.label(
                "Choose a machine; remote identity has not been authenticated."
            )
            layout.addWidget(self.machine_context)
            self.notice = self.label(
                "Public planning only. No remote connection or installation is performed."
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
                    "This reference reserves the future credential slot. No credential is selected, resolved or stored by this planner. Enter only the public server key above; private keys stay in native custody."
                )
            )
            self.identity_notice = self.label(
                "Host identity has not been authenticated. Matching a supplied key and pin does not contact the machine."
            )
            form.addRow(self.identity_notice)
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
                lambda: self._start(
                    "load", lambda: journal.load(client.connection.workspace_id, principal)
                ),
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
            if self._busy or self._invalidated:
                return
            try:
                node = self._registration()
            except (DomainError, ValueError, TypeError):
                self.identity_notice.setText(
                    "Check the address, login user, canonical Ed25519 public key and independently obtained matching fingerprint."
                )
                return
            self.machine_context.setText(
                "Selected machine: "
                + node["username"]
                + "@"
                + node["hostname"]
                + ":"
                + str(node["port"])
                + " · supplied key pin; no authenticated contact"
            )
            if self.pages.currentIndex() == 0:
                self.identity_notice.setText(
                    "Supplied public key matches the expected pin. The host has not been contacted or authenticated."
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
                super().reject()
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
                self._start("load", lambda: journal.load(client.connection.workspace_id, principal))
            elif self._kind == "load":
                self._saved = value
                self.saved.clear()
                for row in value:
                    self.saved.addItem(
                        row["input"]["node"]["hostname"] + " · " + row["manifestSha256"][:12]
                    )
                if not value:
                    self.saved.addItem("No locally saved review for this workspace and principal")
            self._controls()

        def _render(self) -> None:
            assert self._preview
            plan = self._preview["plan"]
            manifest = plan["manifest"]
            self.fingerprint.setText(plan["manifest_sha256"])
            self.compatibility.setText(
                "Supplied facts meet the initial platform checks. Prepare remains unavailable."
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
            enabled = not self._busy and not self._invalidated
            self.pages.setEnabled(enabled)
            self.back.setEnabled(enabled and self.pages.currentIndex() > 0)
            self.next.setEnabled(enabled and self.pages.currentIndex() < 2)
            self.next.setText(
                "Continue to workspace"
                if self.pages.currentIndex() == 0
                else "Generate backend review"
            )
            self.save.setEnabled(enabled and bool(self._preview))
            self.export.setEnabled(enabled and bool(self._preview))
            self.resume.setEnabled(enabled and bool(self._saved))
            self.saved.setEnabled(enabled)

        def invalidate_scope(self, *_args: Any) -> None:
            self._invalidated = True
            self._input = self._preview = None
            self.fingerprint.clear()
            self.resources.clear()
            self.gates.clear()
            self._controls()
            if not self._busy:
                super().reject()

        def reject(self) -> None:
            if self._busy:
                self._pending_close = True
                self.notice.setText(
                    "Finishing the current bounded review operation before returning Home…"
                )
                return
            self._invalidated = True
            super().reject()

        def closeEvent(self, event: Any) -> None:
            if self._busy:
                self.reject()
                event.ignore()
            else:
                self._invalidated = True
                super().closeEvent(event)

    return ProvisioningDialog()
