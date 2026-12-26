"""Native local Potbot workspace shell."""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from typing import Any

from potbot.desktop_state import WEB_UI_URL, DesktopStatus, probe_status
from potbot.domain.errors import CapabilityUnavailableError, DomainError
from potbot.instance import InstanceBusy, InstanceLease, StartupCancelled, request_stop

_DOCK_LAYOUT_KEY = "workspace/dock-layout-v1"
_DOCK_LAYOUT_VERSION = 1


def _workspace_layout_settings() -> Any:
    from PySide6.QtCore import QSettings

    return QSettings(QSettings.Scope.UserScope, "Synsphere", "Potbot")


@dataclass
class _DesktopInterrupt:
    requested: bool = False
    dispatched: bool = False

    def handle(self, _signum: int, _frame: object) -> None:
        # Python can deliver this inside a Qt callback or a lock operation.
        # Defer event locks, file I/O and every Qt call to the normal timer.
        self.requested = True

    def dispatch(self, lease: InstanceLease) -> None:
        if not self.requested or self.dispatched:
            return
        self.dispatched = True
        lease.stopped.set()
        try:
            # Wake a foreground worker's cleanup and a manager-owned service.
            # The full stop after Qt exits also covers a queued task that does
            # not yet own a service lease at the time of this early request.
            request_stop("service", root=lease.root)
        except (DomainError, OSError):
            # Final stop reports and verifies failures outside the Qt callback.
            pass


@contextmanager
def _capture_interrupt() -> Iterator[_DesktopInterrupt]:
    if threading.current_thread() is not threading.main_thread():
        raise CapabilityUnavailableError("The native desktop must run on the main thread.")
    interrupt = _DesktopInterrupt()
    previous = signal.signal(signal.SIGINT, interrupt.handle)
    try:
        yield interrupt
    finally:
        signal.signal(signal.SIGINT, previous)


def main() -> int:
    try:
        with _capture_interrupt() as interrupt:
            with InstanceLease("desktop") as lease:
                from potbot.vibeflow import start_vibeflow

                start_vibeflow()
                result = _run_desktop(lease, interrupt)
            if interrupt.requested:
                # _stop waits for the desktop lease, so release it first. Keep
                # SIGINT trapped while the existing stop path verifies tasks,
                # WSL and PostgreSQL instead of interrupting that cleanup.
                from potbot.oneclick import main as oneclick_main

                stopped = oneclick_main(["stop"])
                return 130 if stopped == 0 else stopped
            return result
    except InstanceBusy as error:
        print("[Potbot] " + str(error), file=sys.stderr, flush=True)
        return 1
    except StartupCancelled as error:
        print("[Potbot] " + str(error), file=sys.stderr, flush=True)
        return 130


def _run_desktop(lease: InstanceLease, interrupt: _DesktopInterrupt) -> int:
    try:
        from PySide6.QtCore import QByteArray, Qt, QTimer, QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import (
            QApplication,
            QDockWidget,
            QFrame,
            QLabel,
            QListWidget,
            QMainWindow,
            QPushButton,
            QVBoxLayout,
            QWidget,
        )
    except ImportError as error:
        raise CapabilityUnavailableError(
            "The native desktop requires the locked PySide6-Essentials runtime."
        ) from error

    from potbot.api.native_applications import create_applications_widget
    from potbot.api.native_history import create_history_widget
    from potbot.api.native_operations_qt import create_operations_widget
    from potbot.desktop_approval_notification import create_review_listener
    from potbot.desktop_approvals import create_approvals_widget
    from potbot.desktop_checked_research import create_checked_research_widget
    from potbot.desktop_coding import create_coding_widget
    from potbot.desktop_settings import create_settings_widget, native_stylesheet
    from potbot.oneclick import start_services

    messages: SimpleQueue[tuple[str, str]] = SimpleQueue()

    class WorkspaceWindow(QMainWindow):  # type: ignore[misc, unused-ignore]  # Optional Qt runtime.
        def __init__(self) -> None:
            super().__init__()
            self._starter: threading.Thread | None = None
            self._closing = False
            self._startup_error = ""
            self._settings_backend_ready = False
            self._layout_settings = _workspace_layout_settings()
            self.setDockOptions(
                QMainWindow.DockOption.AllowNestedDocks | QMainWindow.DockOption.AllowTabbedDocks
            )
            self._window_menu = self.menuBar().addMenu("&Window")
            self.setWindowTitle("Potbot")
            self.resize(1260, 780)
            self.setMinimumSize(860, 560)

            root = QWidget()
            layout = QVBoxLayout(root)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)

            self.banner = QLabel("Starting Potbot…")
            self.banner.setObjectName("startupBanner")
            self.banner.setMinimumHeight(44)
            self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.banner)

            navigation = QListWidget()
            navigation.setObjectName("workspaceNav")
            navigation.addItems(
                [
                    "Chat",
                    "Reasoning graph",
                    "Applications",
                    "Models",
                    "Tools",
                    "Workspace swarm",
                    "Settings",
                    "Preferences",
                    "Checked research",
                    "Operations",
                    "Coding",
                    "Approvals",
                ]
            )
            navigation.setCurrentRow(0)
            self._add_pane(
                "navigation",
                "Workspace navigation",
                navigation,
                Qt.DockWidgetArea.LeftDockWidgetArea,
            )

            content = QFrame()
            content.setObjectName("workspaceCanvas")
            canvas = QVBoxLayout(content)
            eyebrow = QLabel("LOCAL NATIVE WORKSPACE")
            eyebrow.setObjectName("eyebrow")
            title = QLabel("Potbot Workspace")
            title.setObjectName("workspaceTitle")
            explanation = QLabel(
                "The native workspace is available immediately. Backend services, managed WSL, "
                "Xpra and the remote web interface attach as they become ready."
            )
            explanation.setWordWrap(True)
            explanation.setObjectName("workspaceCopy")
            self.history_panel = create_history_widget(self)
            canvas.addWidget(eyebrow)
            canvas.addWidget(title)
            canvas.addWidget(explanation)
            canvas.addWidget(self.history_panel, 1)
            self.settings_panel = create_settings_widget(self)
            self.research_panel = create_checked_research_widget(self)
            self.settings_panel.preferencesChanged.connect(self._apply_preferences)
            self.settings_panel.mutationBusy.connect(navigation.setDisabled)
            settings_dock = self._add_pane(
                "settings",
                "Settings and inventories",
                self.settings_panel,
                Qt.DockWidgetArea.RightDockWidgetArea,
            )
            research_dock = self._add_pane(
                "research",
                "Checked research",
                self.research_panel,
                Qt.DockWidgetArea.RightDockWidgetArea,
            )
            settings_dock.hide()
            research_dock.hide()
            self.operations_panel = create_operations_widget(self)
            operations = self._add_pane(
                "operations",
                "Operations",
                self.operations_panel,
                Qt.DockWidgetArea.RightDockWidgetArea,
            )
            operations.hide()
            self.coding_panel = create_coding_widget(self)
            coding = self._add_pane(
                "coding", "Coding", self.coding_panel, Qt.DockWidgetArea.RightDockWidgetArea
            )
            coding.hide()
            self.approvals_panel = create_approvals_widget(self)
            approvals = self._add_pane(
                "approvals",
                "Approvals",
                self.approvals_panel,
                Qt.DockWidgetArea.RightDockWidgetArea,
            )
            approvals.hide()

            def reveal_approval() -> None:
                self._reveal_pane(approvals)
                navigation.setCurrentRow(11)
                QApplication.alert(self, 0)
                if self.isMinimized():
                    self.showNormal()
                elif not self.isVisible():
                    self.show()
                self.raise_()
                self.activateWindow()

            self.approvals_panel.pendingFound.connect(reveal_approval)

            def review_from_tray() -> None:
                reveal_approval()
                self.approvals_panel.review_notification()

            self._approval_review_listener = create_review_listener(self, review_from_tray)

            def select_panel(index: int) -> None:
                if index in (0, 1):
                    self.history_panel.tabs.setCurrentIndex(index)
                    return
                if index == 11:
                    self._reveal_pane(approvals)
                    return
                if index == 10:
                    self._reveal_pane(coding)
                    return
                if index == 9:
                    self._reveal_pane(operations)
                    return
                if index == 8:
                    self._reveal_pane(research_dock)
                    return
                if index == 2:
                    self._reveal_pane(applications)
                    return
                section = {3: "models", 4: "tools", 5: "swarm", 6: "overview", 7: "appearance"}.get(
                    index
                )
                if section is not None:
                    self._reveal_pane(settings_dock)
                    self.settings_panel.open_section(section)

            navigation.currentRowChanged.connect(select_panel)
            navigation.itemActivated.connect(lambda item: select_panel(navigation.row(item)))

            def reopen_selected() -> None:
                index = navigation.currentRow()
                pane = {
                    2: applications,
                    8: research_dock,
                    9: operations,
                    10: coding,
                    11: approvals,
                }.get(index)
                if pane is None and 3 <= index <= 7:
                    pane = settings_dock
                if pane is not None and not pane.isVisible():
                    select_panel(index)

            navigation.itemClicked.connect(reopen_selected)
            layout.addWidget(content, 1)
            self.setCentralWidget(root)

            status_body = QWidget()
            status_layout = QVBoxLayout(status_body)
            self.status_labels: dict[str, QLabel] = {}
            for key, label in (
                ("config", "Workspace configuration"),
                ("backend", "Backend / managed WSL"),
                ("xpra", "Xpra applications"),
                ("web", "Remote web interface"),
            ):
                row = QLabel(label + " · waiting")
                row.setObjectName("statusRow")
                status_layout.addWidget(row)
                self.status_labels[key] = row
            status_layout.addStretch(1)
            self.retry_button = QPushButton("Retry startup")
            self.retry_button.clicked.connect(self.start_stack)
            status_layout.addWidget(self.retry_button)
            self.web_button = QPushButton("Open remote web interface")
            self.web_button.clicked.connect(self._open_web)
            self.web_button.setEnabled(False)
            status_layout.addWidget(self.web_button)
            self._add_pane(
                "status", "Startup status", status_body, Qt.DockWidgetArea.RightDockWidgetArea
            )

            self.applications_panel = create_applications_widget(
                self,
                empty_message="No X applications are running yet. The workspace remains available.",
            )
            applications = self._add_pane(
                "applications",
                "Workspace applications",
                self.applications_panel,
                Qt.DockWidgetArea.BottomDockWidgetArea,
            )

            self._default_dock_layout = self.saveState(_DOCK_LAYOUT_VERSION)
            self._window_menu.addSeparator()
            reset = self._window_menu.addAction("Reset window layout")
            reset.setObjectName("resetWorkspaceDockLayout")
            reset.triggered.connect(self._reset_dock_layout)
            state = self._layout_settings.value(_DOCK_LAYOUT_KEY)
            if isinstance(state, QByteArray) and 0 < state.size() <= 65536:
                if not self.restoreState(state, _DOCK_LAYOUT_VERSION):
                    self._reset_dock_layout()

            self.setStyleSheet(native_stylesheet("dark"))

            self.timer = QTimer(self)
            self.timer.timeout.connect(self._refresh)
            self.timer.start(800)
            self._refresh()

        @staticmethod
        def _reveal_pane(dock: QDockWidget) -> None:
            dock.show()
            dock.raise_()
            if dock.isFloating():
                dock.activateWindow()

        def _add_pane(
            self, key: str, title: str, body: QWidget, area: Qt.DockWidgetArea
        ) -> QDockWidget:
            dock = QDockWidget(title, self)
            dock.setObjectName(f"workspaceDock-{key}")
            dock.setWidget(body)
            self.addDockWidget(area, dock)
            pane_menu = self._window_menu.addMenu(title)
            pane_menu.addAction(dock.toggleViewAction())
            toggle = pane_menu.addAction("Undock pane")
            toggle.setObjectName(f"workspaceFloat-{key}")
            dock.topLevelChanged.connect(
                lambda floating: toggle.setText("Redock pane" if floating else "Undock pane")
            )

            def set_floating() -> None:
                dock.setFloating(not dock.isFloating())
                self._reveal_pane(dock)

            toggle.triggered.connect(set_floating)

            def place(target: Qt.DockWidgetArea) -> None:
                dock.setFloating(False)
                self.addDockWidget(target, dock)
                self._reveal_pane(dock)

            for label, target in (
                ("Left", Qt.DockWidgetArea.LeftDockWidgetArea),
                ("Right", Qt.DockWidgetArea.RightDockWidgetArea),
                ("Top", Qt.DockWidgetArea.TopDockWidgetArea),
                ("Bottom", Qt.DockWidgetArea.BottomDockWidgetArea),
            ):
                action = pane_menu.addAction("Dock " + label.lower())
                action.setObjectName(f"workspaceDock-{key}-{label.lower()}")
                action.triggered.connect(lambda _checked=False, target=target: place(target))
            return dock

        def _reset_dock_layout(self) -> None:
            self.restoreState(self._default_dock_layout, _DOCK_LAYOUT_VERSION)
            self._layout_settings.remove(_DOCK_LAYOUT_KEY)

        def _apply_preferences(self, settings: dict[str, object]) -> None:
            application = QApplication.instance()
            assert isinstance(application, QApplication)
            system_dark = application.styleHints().colorScheme() == Qt.ColorScheme.Dark
            self.setStyleSheet(native_stylesheet(str(settings.get("theme", "system")), system_dark))

        def closeEvent(self, event: Any) -> None:
            if self._closing:
                super().closeEvent(event)
                return
            if self._starter is not None and self._starter.is_alive():
                # Preserve ownership until the setup worker acknowledges this.
                # The shared event also covers a worker not yet inside _start.
                lease.stopped.set()
                self.banner.setText("Cancelling Potbot startup…")
                event.ignore()
                return
            self._closing = True
            self.applications_panel.end_view()
            if self._approval_review_listener is not None:
                self._approval_review_listener.close()
            self.approvals_panel.close()
            self._layout_settings.setValue(_DOCK_LAYOUT_KEY, self.saveState(_DOCK_LAYOUT_VERSION))
            self._layout_settings.sync()
            self.timer.stop()
            # A floating dock is a top-level Qt window. Closing the workspace
            # must also hide those windows, without persisting the teardown.
            for pane in self.findChildren(
                QDockWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
            ):
                pane.hide()
            self.research_panel.close()
            self.operations_panel.close()
            self.coding_panel.close()
            self.settings_panel.close()
            super().closeEvent(event)

        def start_stack(self, _checked: bool = False) -> None:
            if lease.stopped.is_set():
                return
            if self._starter is not None and self._starter.is_alive():
                return
            self._startup_error = ""
            self.retry_button.setEnabled(False)

            def worker() -> None:
                try:
                    code = start_services(open_browser=False, stop_event=lease.stopped)
                    if code:
                        messages.put(("error", "Potbot startup returned a non-zero status."))
                    else:
                        messages.put(("complete", "Supervised services are running."))
                except DomainError as error:
                    messages.put(("error", str(error)))
                except Exception:
                    messages.put(
                        ("error", "Potbot startup failed; inspect the local service logs.")
                    )

            self._starter = threading.Thread(
                target=worker, name="potbot-native-startup", daemon=True
            )
            self._starter.start()

        def _open_web(self, _checked: bool = False) -> None:
            QDesktopServices.openUrl(QUrl(WEB_UI_URL))

        @staticmethod
        def _label(online: bool, waiting: str = "starting") -> str:
            return "online" if online else waiting

        def _apply(self, status: DesktopStatus) -> None:
            self.banner.setText(self._startup_error or status.banner)
            self.status_labels["config"].setText(
                "Workspace configuration · " + self._label(status.configured, "preparing")
            )
            self.status_labels["backend"].setText(
                "Backend / managed WSL · " + self._label(status.backend)
            )
            self.status_labels["xpra"].setText(
                "Xpra applications · "
                + self._label(
                    status.xpra, "failed/unreachable" if status.xpra_failed else "starting"
                )
            )
            self.operations_panel.xpra.setText(self.status_labels["xpra"].text())
            self.status_labels["web"].setText("Remote web interface · " + self._label(status.web))
            self.web_button.setEnabled(status.web)
            if status.backend and not self._settings_backend_ready:
                self.settings_panel.backend_available()
            self._settings_backend_ready = status.backend
            self.retry_button.setEnabled(self._starter is None or not self._starter.is_alive())
            self.applications_panel.readiness(status.web, status.xpra, status.xpra_detail)
            self.approvals_panel.readiness(status.web, status.xpra)

        def _refresh(self) -> None:
            interrupt.dispatch(lease)
            if lease.stopped.is_set():
                self.retry_button.setEnabled(False)
                self.banner.setText("Stopping Potbot…")
                # Keep the desktop lease until its startup thread finishes so
                # stop cannot report success while setup is still running.
                if self._starter is None or not self._starter.is_alive():
                    self.close()
                    application = QApplication.instance()
                    if application is not None:
                        application.quit()
                return
            while True:
                try:
                    kind, message = messages.get_nowait()
                except Empty:
                    break
                if kind == "error":
                    self._startup_error = message
                elif kind == "complete":
                    self._startup_error = ""
            self._apply(probe_status())

    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("Potbot")
    application.setOrganizationName("Synsphere")
    window = WorkspaceWindow()
    window.show()
    QTimer.singleShot(0, window.start_stack)
    return int(application.exec())


if __name__ == "__main__":
    raise SystemExit(main())
