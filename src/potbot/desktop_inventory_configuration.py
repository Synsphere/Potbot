"""Optional native Qt review for local managed-service inventory selection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from potbot import service_inventory
from potbot.desktop_settings_client import NativeConnection
from potbot.domain.errors import DomainError


def create_inventory_configuration_dialog(
    parent: Any, connection: NativeConnection, principal_id: str
) -> Any:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QCheckBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPlainTextEdit,
        QPushButton,
        QVBoxLayout,
    )

    context = (connection.workspace_id, principal_id, connection.base)
    saved = service_inventory.current(*context)

    class InventoryDialog(QDialog):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.selection: dict[str, Any] | None = None
            self.result_record: dict[str, Any] | None = None
            self.setWindowTitle("Configure local inventory")
            self.setObjectName("inventoryConfigurationDialog")
            self.resize(760, 640)
            layout = QVBoxLayout(self)
            help_text = QLabel(
                "Choose this Home workspace's project inventory profile. Review its project and roots before saving. The backend will use the selection on the next service start."
            )
            help_text.setTextFormat(Qt.TextFormat.PlainText)
            help_text.setWordWrap(True)
            layout.addWidget(help_text)
            row = QHBoxLayout()
            self.path = QLineEdit(saved["profile"] or "")
            self.path.setObjectName("inventoryProfilePath")
            self.path.setAccessibleName("Local inventory profile file")
            self.path.setPlaceholderText("Select a potbot-local-inventory/v1 JSON profile")
            browse = QPushButton("Browse…")
            browse.setObjectName("inventoryProfileBrowse")
            row.addWidget(self.path, 1)
            row.addWidget(browse)
            layout.addLayout(row)
            self.disable = QCheckBox("Disable local inventory observations")
            self.disable.setObjectName("inventoryProfileDisable")
            layout.addWidget(self.disable)
            self.preview = QPushButton("Review selected profile")
            self.preview.setObjectName("inventoryProfileReview")
            layout.addWidget(self.preview)
            self.details = QPlainTextEdit()
            self.details.setReadOnly(True)
            self.details.setAccessibleName("Reviewed local inventory configuration")
            layout.addWidget(self.details, 1)
            self.confirm = QCheckBox("Save this reviewed selection for the next service start")
            self.confirm.setObjectName("inventoryProfileConfirm")
            layout.addWidget(self.confirm)
            self.notice = QLabel("No changes saved. Review reads configuration only.")
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            self.save = buttons.addButton("Save selection", QDialogButtonBox.ButtonRole.AcceptRole)
            self.save.setObjectName("inventoryProfileSave")
            self.save.setEnabled(False)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)
            self.path.textChanged.connect(self.invalidate)
            self.disable.toggled.connect(self.invalidate)
            self.confirm.toggled.connect(
                lambda checked: self.save.setEnabled(checked and self.selection is not None)
            )
            browse.clicked.connect(self.browse)
            self.preview.clicked.connect(self.review)
            self.save.clicked.connect(self.apply)

        def invalidate(self, *_args: Any) -> None:
            self.selection = None
            self.confirm.setChecked(False)
            self.save.setEnabled(False)
            self.details.clear()
            self.path.setEnabled(not self.disable.isChecked())
            self.notice.setText("Selection changed. Review again before saving.")

        def browse(self) -> None:
            selected, _ = QFileDialog.getOpenFileName(
                self, "Choose inventory profile", self.path.text(), "JSON profiles (*.json)"
            )
            if selected:
                self.path.setText(selected)

        def review(self) -> None:
            self.invalidate()
            try:
                if not self.disable.isChecked() and not self.path.text().strip():
                    self.notice.setText("Choose a profile file or explicitly disable observations.")
                    return
                self.selection = service_inventory.review(
                    *context,
                    None if self.disable.isChecked() else Path(self.path.text()),
                )
                if self.selection["profile"] is None:
                    text = (
                        "Local inventory observations will be disabled on the next service start."
                    )
                else:
                    model_roots = "\n".join("  " + item for item in self.selection["modelRoots"])
                    tool_roots = "\n".join("  " + item for item in self.selection["toolRoots"])
                    text = (
                        "Backend: "
                        + self.selection["nodeLabel"]
                        + "\nWorkspace: "
                        + self.selection["workspaceId"]
                        + "\n\nProject directory:\n"
                        + self.selection["projectRoot"]
                        + "\n\nModel directories, relative to project:\n"
                        + (model_roots or "  None selected")
                        + "\n\nTool package directories, relative to project:\n"
                        + (tool_roots or "  None selected")
                    )
                self.details.setPlainText(text)
                self.notice.setText(
                    "Review complete. No roots scanned, packages imported or service restarted."
                )
            except (DomainError, OSError, ValueError):
                self.notice.setText(
                    "Profile unavailable or invalid for this native Home workspace. Nothing saved."
                )

        def apply(self) -> None:
            if self.selection is None or not self.confirm.isChecked():
                return
            try:
                self.result_record = service_inventory.apply(*context, self.selection)
            except (DomainError, OSError, ValueError):
                self.invalidate()
                self.notice.setText(
                    "Save not confirmed. Configuration may have changed. Review current values before retrying."
                )
                return
            self.accept()

    return InventoryDialog()
