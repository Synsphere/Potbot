"""Native provider-route discovery and schema-driven credential configuration."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from potbot.desktop_provider_client import NativeProviderClient, configuration_values
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError

_STATUS = {
    "configured": "Configured",
    "missing": "Credential required",
    "configuration_required": "Configuration required",
    "ready": "Ready",
    "invalid_configuration": "Public configuration needs repair",
    "external": "Official service",
    "unavailable": "Unavailable",
    "retired": "Retired",
    "invalid_environment": "Invalid environment override",
    "invalid_vault": "Invalid vault entry",
    "vault_unavailable": "Vault unavailable",
}


def create_provider_dialog(
    parent: Any,
    client: NativeSettingsClient,
    principal_id: str,
) -> Any:
    from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal, Slot
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFormLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QScrollArea,
        QSplitter,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    class Completion(QObject):  # type: ignore[misc, unused-ignore]
        done = Signal(object)

    class Task(QRunnable):  # type: ignore[misc, unused-ignore]
        def __init__(self, epoch: int, kind: str, work: Callable[[], Any]) -> None:
            super().__init__()
            self.epoch, self.kind, self.work = epoch, kind, work
            self.completion = Completion()

        def run(self) -> None:
            result, error = None, None
            try:
                result = self.work()
            except NativeSettingsError as failure:
                error = failure.code
            except Exception:
                error = "unavailable"
            self.completion.done.emit((self.epoch, self.kind, result, error))

    class ProviderDialog(QDialog):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.setWindowTitle("Providers and access routes")
            self.setObjectName("providerSettingsDialog")
            self.resize(1120, 800)
            self.setMinimumSize(720, 560)
            self.api = NativeProviderClient(client, principal_id)
            self._catalog: dict[str, Any] | None = None
            self._selected: dict[str, Any] | None = None
            self._fields: dict[str, Any] = {}
            self._busy = False
            self._mutating = False
            self._closed = False
            self._epoch = 0
            self._job: Task | None = None
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(1)
            layout = QVBoxLayout(self)
            self.profile = self.label("Loading the operator's provider catalogue…")
            layout.addWidget(self.profile)
            layout.addWidget(
                self.label(
                    "Discover APIs, official MCP services, local runtimes and external services. "
                    "Credentials stay in the backend operator's native OS vault."
                )
            )
            toolbar = QHBoxLayout()
            self.search = QLineEdit()
            self.search.setObjectName("providerSearch")
            self.search.setAccessibleName("Search provider routes and access plans")
            self.search.setPlaceholderText("Provider, capability, or access plan")
            self.access = QComboBox()
            self.access.setObjectName("providerAccess")
            self.access.setAccessibleName("Access route")
            self.access.addItem("All access routes", "")
            self.refresh = QPushButton("Refresh status")
            self.refresh.setObjectName("providerRefresh")
            toolbar.addWidget(self.search, 2)
            toolbar.addWidget(self.access)
            toolbar.addWidget(self.refresh)
            layout.addLayout(toolbar)
            self.notice = self.label("Loading provider configuration…")
            self.notice.setObjectName("providerNotice")
            layout.addWidget(self.notice)
            self.routes = QTreeWidget()
            self.routes.setObjectName("providerRoutes")
            self.routes.setAccessibleName("Available provider routes")
            self.routes.setHeaderLabels(["Provider", "Access", "Status"])
            self.routes.setRootIsDecorated(False)
            self.routes.setAlternatingRowColors(True)
            self.routes.setSortingEnabled(True)
            self.routes.sortItems(0, Qt.SortOrder.AscendingOrder)
            detail = QWidget()
            detail_layout = QVBoxLayout(detail)
            self.heading = self.label("Select a provider route")
            self.heading.setObjectName("settingsHeading")
            detail_layout.addWidget(self.heading)
            self.details = QPlainTextEdit()
            self.details.setReadOnly(True)
            self.details.setObjectName("providerDetails")
            self.details.setAccessibleName("Capabilities and access plan limitations")
            self.details.setMinimumHeight(170)
            detail_layout.addWidget(self.details, 1)
            self.documentation = QPushButton("Open official setup documentation")
            self.documentation.setObjectName("providerDocumentation")
            detail_layout.addWidget(self.documentation)
            self.form_widget = QWidget()
            self.form = QFormLayout(self.form_widget)
            self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(self.form_widget)
            scroll.setMinimumHeight(160)
            detail_layout.addWidget(scroll, 1)
            actions = QHBoxLayout()
            self.save = QPushButton("Save configuration")
            self.save.setObjectName("providerSave")
            self.remove = QPushButton("Remove credential")
            self.remove.setObjectName("providerRemove")
            self.discover = QPushButton("Refresh models")
            self.discover.setObjectName("providerDiscover")
            actions.addWidget(self.save)
            actions.addWidget(self.remove)
            actions.addWidget(self.discover)
            detail_layout.addLayout(actions)
            splitter = QSplitter()
            splitter.addWidget(self.routes)
            splitter.addWidget(detail)
            splitter.setStretchFactor(0, 2)
            splitter.setStretchFactor(1, 3)
            layout.addWidget(splitter, 1)
            layout.addWidget(
                self.label(
                    "Consumer app allowances, API balances, official MCP plans and compute credits "
                    "have separate eligibility. Saved configuration does not grant model or tool execution permission."
                )
            )
            self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            self.buttons.rejected.connect(self.reject)
            layout.addWidget(self.buttons)
            self.search.textChanged.connect(self.render_routes)
            self.access.currentIndexChanged.connect(self.render_routes)
            self.routes.currentItemChanged.connect(self.select_route)
            self.refresh.clicked.connect(self.reload)
            self.save.clicked.connect(lambda: self.apply("save"))
            self.remove.clicked.connect(lambda: self.apply("remove"))
            self.discover.clicked.connect(lambda: self.apply("discover"))
            self.documentation.clicked.connect(self.open_documentation)
            self.controls()
            QTimer.singleShot(0, self.reload)

        @staticmethod
        def label(value: str) -> Any:
            control = QLabel(value)
            control.setTextFormat(Qt.TextFormat.PlainText)
            control.setWordWrap(True)
            return control

        def reject(self) -> None:
            if self._mutating:
                return
            self._closed = True
            self._epoch += 1
            self.clear_fields()
            super().reject()

        def closeEvent(self, event: Any) -> None:
            if self._mutating:
                event.ignore()
            else:
                self.reject()
                event.accept()

        def invalidate_scope(self, *_args: Any) -> None:
            self._closed = True
            self._epoch += 1
            self.clear_fields()
            QDialog.reject(self)

        def start(self, kind: str, work: Callable[[], Any]) -> None:
            if self._busy or self._closed:
                return
            self._busy = True
            self._mutating = kind in {"save", "remove"}
            self._job = Task(self._epoch, kind, work)
            self._job.completion.done.connect(self.completed)
            self.controls()
            self.pool.start(self._job)

        def reload(self) -> None:
            if self._busy:
                return
            self.notice.setText("Loading provider routes and credential status…")
            self.start("read", self.api.read)

        @Slot(object)
        def completed(self, outcome: Any) -> None:
            epoch, kind, result, error = outcome
            self._job = None
            self._busy = self._mutating = False
            if self._closed or epoch != self._epoch:
                return
            if error:
                self.notice.setText(
                    str(NativeSettingsError(error)) + " Refresh status before retrying."
                )
                self.controls()
                return
            if kind == "read":
                self._catalog = result
                self.profile.setText(
                    "Workspace: "
                    + client.connection.name
                    + " · Credential profile: "
                    + result["profile"]
                )
                selected = self.access.currentData()
                self.access.blockSignals(True)
                self.access.clear()
                self.access.addItem("All access routes", "")
                for access in sorted({item["access"] for item in result["providers"]}):
                    self.access.addItem(access.replace("_", " ").capitalize(), access)
                self.access.setCurrentIndex(max(0, self.access.findData(selected)))
                self.access.blockSignals(False)
                self.render_routes()
                self.notice.setText(
                    f"{len(result['providers'])} provider profiles available. Select a route to inspect its setup and access plan."
                )
            elif kind in {"save", "remove"}:
                if self._catalog is not None:
                    self._catalog["providers"] = [
                        result if item["id"] == result["id"] else item
                        for item in self._catalog["providers"]
                    ]
                self.render_routes()
                self.notice.setText(
                    "Configuration saved."
                    if kind == "save"
                    else "Credential removed. Public configuration was retained."
                )
            else:
                if not result["verified"]:
                    self.notice.setText(
                        "Model metadata request: " + result["status"].replace("_", " ") + "."
                    )
                else:
                    suffix = (
                        " Workspace roster updated."
                        if result["catalogUpdated"]
                        else " Workspace roster was not updated."
                    )
                    self.notice.setText(f"{result['modelCount']} models reported." + suffix)
            self.controls()

        def render_routes(self, *_args: Any) -> None:
            selected = self._selected["id"] if self._selected else ""
            self.routes.blockSignals(True)
            self.routes.clear()
            query = self.search.text().strip().lower()
            access = self.access.currentData()
            chosen = None
            for provider in (self._catalog or {}).get("providers", []):
                haystack = " ".join(
                    [
                        provider["id"],
                        provider["label"],
                        provider["notes"],
                        *provider["operations"],
                        *(
                            " ".join([route["label"], route["entitlement"], route["constraints"]])
                            for route in provider["routes"]
                        ),
                    ]
                )
                if (
                    access
                    and access != provider["access"]
                    or query
                    and query not in haystack.lower()
                ):
                    continue
                item = QTreeWidgetItem(
                    [
                        provider["label"],
                        provider["access"].replace("_", " "),
                        _STATUS[provider["status"]],
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, provider)
                self.routes.addTopLevelItem(item)
                if provider["id"] == selected:
                    chosen = item
            if chosen is None and self.routes.topLevelItemCount():
                chosen = self.routes.topLevelItem(0)
            if chosen is not None:
                self.routes.setCurrentItem(chosen)
            self.routes.blockSignals(False)
            self.select_route(chosen)
            self.routes.resizeColumnToContents(0)

        def clear_fields(self) -> None:
            for control in self._fields.values():
                if isinstance(control, QLineEdit):
                    control.clear()
            self._fields.clear()
            while self.form.rowCount():
                self.form.removeRow(0)

        def select_route(self, current: Any, *_args: Any) -> None:
            self.clear_fields()
            self._selected = current.data(0, Qt.ItemDataRole.UserRole) if current else None
            provider = self._selected
            if provider is None:
                self.heading.setText("No matching provider routes")
                self.details.clear()
                self.controls()
                return
            self.heading.setText(provider["label"])
            lines = [
                "Access: " + provider["access"].replace("_", " "),
                "Status: " + _STATUS[provider["status"]],
                "Capabilities: "
                + (
                    ", ".join(value.replace("_", " ") for value in provider["operations"])
                    or "Official service access"
                ),
                "",
                provider["notes"],
            ]
            if provider["source"]:
                lines += [
                    "",
                    "Credential source: "
                    + (
                        "Native OS vault"
                        if provider["source"] == "native_vault"
                        else str(provider["environmentVariable"]) + " environment override"
                    ),
                ]
            if provider["authType"] == "access_token":
                lines += [
                    "",
                    "Obtain an access token through the provider's official authorization flow. Saving it does not register an OAuth client or configure automatic refresh.",
                ]
            if provider["status"] == "invalid_configuration":
                lines += ["", "Repair public configuration before removing the credential."]
            for route in provider["routes"]:
                lines += [
                    "",
                    route["label"],
                    "Access plan: " + route["entitlement"],
                    route["constraints"],
                    route["link"],
                ]
            if provider["reasoningSupported"]:
                lines += [
                    "",
                    "Text reasoning follows model discovery, provider policy, role and budget rules.",
                ]
            elif provider["configurationSchema"]:
                lines += [
                    "",
                    "This route supports its listed capabilities and is not added to the text reasoning model selector.",
                ]
            if not provider["configurationSchema"]:
                lines += [
                    "",
                    "Use the official service or client linked above. No provider credentials are configured here for this route.",
                ]
            if not provider["configurationEditable"] and any(
                not field["secret"] for field in provider["configurationSchema"]
            ):
                lines += [
                    "",
                    "Public endpoint settings are managed by the operator's admitted provider policy.",
                ]
            self.details.setPlainText("\n".join(lines))
            for field in provider["configurationSchema"]:
                name = field["name"]
                title = (
                    provider["credentialLabel"]
                    if name == "api_key"
                    else name.replace("_", " ").capitalize()
                )
                if not field["required"]:
                    title += " (optional)"
                control: Any
                if field["kind"] == "choice":
                    control = QComboBox()
                    control.addItems(field["choices"])
                    control.setCurrentText(
                        provider["configuration"].get(name, field["default"] or "")
                    )
                else:
                    control = QLineEdit()
                    control.setMaxLength(4096)
                    if field["secret"]:
                        control.setEchoMode(QLineEdit.EchoMode.Password)
                        control.setPlaceholderText(
                            "Leave blank to keep the saved credential"
                            if provider["credentialConfigured"]
                            else "Enter " + title.lower()
                        )
                    else:
                        control.setText(provider["configuration"].get(name, field["default"] or ""))
                        control.setPlaceholderText(field["description"])
                control.setObjectName("providerField_" + name)
                control.setAccessibleName(title)
                control.setToolTip(
                    "Encrypted in the native credential vault. Only enter a new value."
                    if field["secret"]
                    else field["description"]
                )
                self._fields[name] = control
                self.form.addRow(self.label(title), control)
            self.controls()

        def open_documentation(self) -> None:
            if self._selected and self._selected["docsUrl"]:
                QDesktopServices.openUrl(QUrl(self._selected["docsUrl"]))

        def apply(self, kind: str) -> None:
            provider = self._selected
            if self._busy or not provider:
                return
            values: dict[str, str] = {}
            if kind == "save":
                try:
                    values = configuration_values(
                        provider,
                        {
                            name: control.currentText()
                            if isinstance(control, QComboBox)
                            else control.text()
                            for name, control in self._fields.items()
                        },
                    )
                except ValueError as error:
                    self.notice.setText(str(error) or "Check the configuration fields.")
                    return
            title = {
                "save": "Save provider configuration",
                "remove": "Remove provider credential",
                "discover": "Refresh model metadata",
            }[kind]
            description = {
                "save": "Save these settings in the operator profile? Secret values go to the native OS credential vault.",
                "remove": "Remove the saved credential from the native OS vault? Public configuration is retained.",
                "discover": "Send a read-only model metadata request to this provider?",
            }[kind]
            confirmed = QMessageBox.question(
                self,
                title,
                provider["label"] + "\n\n" + description,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirmed != QMessageBox.StandardButton.Yes:
                values.clear()
                return
            for field in provider["configurationSchema"]:
                if field["secret"]:
                    self._fields[field["name"]].clear()
            self.notice.setText(title + "…")

            def work() -> Any:
                try:
                    if kind == "save":
                        return self.api.save(provider, values)
                    if kind == "remove":
                        return self.api.remove(provider)
                    return self.api.discover(provider)
                finally:
                    values.clear()

            self.start(kind, work)

        def controls(self) -> None:
            provider = self._selected
            self.search.setEnabled(not self._busy)
            self.access.setEnabled(not self._busy)
            self.routes.setEnabled(not self._busy)
            self.refresh.setEnabled(not self._busy)
            self.documentation.setEnabled(bool(provider and provider["docsUrl"]) and not self._busy)
            self.save.setEnabled(bool(provider and provider["editable"]) and not self._busy)
            self.remove.setEnabled(
                bool(
                    provider
                    and provider["status"] != "invalid_configuration"
                    and provider["source"] == "native_vault"
                    and provider["credentialEditable"]
                )
                and not self._busy
            )
            self.discover.setVisible(bool(provider and provider["modelDiscoverySupported"]))
            self.discover.setEnabled(
                bool(provider and provider["configured"] and provider["modelDiscoverySupported"])
                and not self._busy
            )
            if provider:
                for field in provider["configurationSchema"]:
                    self._fields[field["name"]].setEnabled(
                        not self._busy
                        and provider[
                            "credentialEditable" if field["secret"] else "configurationEditable"
                        ]
                    )
            self.buttons.setEnabled(not self._mutating)

    return ProviderDialog()
