"""Qt dock windows over the maintained offline Xpra HTML5 decoder/frame adapter."""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs

from potbot.desktop_remote_applications_client import RemoteApplicationsClient
from potbot.desktop_remote_viewer_server import ViewerAssets, ViewerServer
from potbot.desktop_settings_client import NativeSettingsClient, NativeSettingsError, _token


def create_viewer(parent: Any, api: RemoteApplicationsClient, epoch: str) -> Any:
    def open_remote() -> tuple[Any, dict[str, Any]]:
        setup = _token(api.client.connection.setup())
        # Keep the existing native capability only in this scoped
        # Python viewer. No keyring lookup is repeated per video chunk.
        cached = NativeSettingsClient(
            replace(api.client.connection, setup=lambda: setup), api.client.transport
        )
        client = RemoteApplicationsClient(cached, api.principal, api.connection)
        remote = client.viewer("open", {"guiEpoch": epoch})
        return client, remote

    return create_window_stream(
        parent,
        api.client.connection.workspace_id,
        api.connection["nodeId"][:8],
        epoch,
        ViewerServer,
        open_remote,
    )


def create_window_stream(
    parent: Any, workspace: str, label: str, epoch: str, server_type: Any, open_stream: Any
) -> Any:
    """Share the isolated decoder and native docks across Home and remote transports."""
    from PySide6.QtCore import QFile, QIODevice, QObject, Qt, QTimer, QUrl, Signal, Slot
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import (
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineSettings,
        QWebEngineUrlRequestInterceptor,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QDockWidget

    private = label == "Private sign-in"
    log = logging.getLogger(__name__)

    class Events(QObject):  # type: ignore[misc, unused-ignore]
        opened = Signal(object)
        inputChanged = Signal(bool)
        lost = Signal()

    class Interceptor(QWebEngineUrlRequestInterceptor):  # type: ignore[misc, unused-ignore]
        def interceptRequest(self, info: Any) -> None:
            url = info.requestUrl()
            text = url.toString()
            local = (
                url.scheme() in {"http", "ws"}
                and url.host() == "127.0.0.1"
                and url.port() == viewer.server.port
            )
            resource = (
                text == "qrc:///qtwebchannel/qwebchannel.js"
                or text.startswith("blob:" + viewer.server.origin + "/")
                or text.startswith("data:image/")
            )
            info.block(not (local or resource))

    class Bridge(QObject):  # type: ignore[misc, unused-ignore]
        @Slot(str, result=bool)  # type: ignore[misc, untyped-decorator, unused-ignore]
        def windowEvent(self, raw: str) -> bool:
            if viewer.closed or len(raw.encode()) > 4096:
                return False
            try:
                value = json.loads(raw)
                identity = value["id"]
                generation = value["generation"]
                if (
                    not isinstance(identity, str)
                    or re.fullmatch(r"xwin-[a-f0-9]{1,8}", identity) is None
                    or type(generation) is not int
                    or not 1 <= generation <= 0x7FFFFFFF
                ):
                    return False
                key = (identity, generation)
                if value["kind"] == "close" and set(value) == {"kind", "id", "generation"}:
                    dock = viewer.docks.pop(key, None)
                    if dock is not None:
                        dock.close()
                        dock.deleteLater()
                    viewer.pending.pop(key, None)
                    return True
                if (
                    set(value) != {"kind", "id", "generation", "title", "width", "height", "x", "y"}
                    or value["kind"] != "open"
                    or not isinstance(value["title"], str)
                    or len(value["title"]) > 120
                    or any(type(value[name]) is not int for name in ("width", "height", "x", "y"))
                    or not 1 <= value["width"] <= 1920
                    or not 1 <= value["height"] <= 1200
                    or any(abs(value[name]) > 32768 for name in ("x", "y"))
                ):
                    return False
                if len(viewer.docks) + len(viewer.pending) >= 32:
                    return False
                viewer.pending[key] = value
                return True
            except Exception:
                return False

        @Slot()  # type: ignore[misc, untyped-decorator, unused-ignore]
        def transportLost(self) -> None:
            viewer.transport_lost()

    class Page(QWebEnginePage):  # type: ignore[misc, unused-ignore]
        def __init__(self, view: Any, *, hub: bool = False) -> None:
            super().__init__(viewer.profile, view)
            self.hub = hub
            self.permissionRequested.connect(lambda permission: permission.deny())

        def acceptNavigationRequest(self, url: Any, kind: Any, main: bool) -> bool:
            return bool(
                url.toString() == "about:blank"
                or (
                    url.scheme() == "http"
                    and url.host() == "127.0.0.1"
                    and url.port() == viewer.server.port
                    and url.path()
                    in {"/native/hub.html", "/native/window.html", "/xpra-html5/index.html"}
                )
            )

        def createWindow(self, kind: Any) -> Any:
            if not self.hub or viewer.closed or not viewer.pending:
                return None
            dock = Dock("Native application · " + label, parent)
            view = QWebEngineView(dock)
            view.setMinimumSize(360, 240)
            page = Page(view)
            view.setPage(page)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            dock.view = view
            dock.setWidget(view)
            dock.setObjectName("nativeXpraWindow")
            parent.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
            dock.resize(640, 440)

            def loaded(url: Any) -> None:
                if url.path() != "/native/window.html":
                    return
                try:
                    query = parse_qs(url.query(), strict_parsing=True)
                    if set(query) != {"id", "generation"} or any(
                        len(v) != 1 for v in query.values()
                    ):
                        raise ValueError
                    key = (query["id"][0], int(query["generation"][0]))
                    if key in viewer.docks:
                        if viewer.docks[key] is dock:
                            return
                        raise ValueError("Original native window already has a dock")
                    metadata = viewer.pending.pop(key)
                    dock.setWindowTitle(label + " · " + metadata["title"])
                    viewer.docks[key] = dock
                    if private:
                        # An interactive sign-in must be an independent visible
                        # operator window, not a dock buried behind workspace panes.
                        dock.setFloating(True)
                        dock.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                        screen = parent.screen()
                        if screen is not None:
                            area = screen.availableGeometry()
                            dock.resize(min(960, area.width()), min(720, area.height()))
                            dock.move(area.center() - dock.rect().center())
                    dock.show()
                    if private:
                        dock.raise_()
                        dock.activateWindow()
                        QApplication.alert(dock, 0)
                        log.warning(
                            "Private viewer: native window presented (count=%d)", len(viewer.docks)
                        )
                except Exception:
                    if private:
                        log.warning("Private viewer: native window binding rejected")
                    for retained, existing in list(viewer.docks.items()):
                        if existing is dock:
                            viewer.docks.pop(retained)
                    dock.close()
                    dock.deleteLater()

            page.urlChanged.connect(loaded)
            return page

        def javaScriptConsoleMessage(
            self, level: Any, message: str, line: int, source: str
        ) -> None:
            # Upstream exceptions may contain a one-use viewer ticket. Do not
            # write decoder diagnostics or request URLs into application logs.
            return None

    class Dock(QDockWidget):  # type: ignore[misc, unused-ignore]
        view: Any = None

        def closeEvent(self, event: Any) -> None:
            if self.view is not None:
                self.view.page().runJavaScript("window.potbotNativeDetach?.()")
            super().closeEvent(event)

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            if self.view is not None:
                self.view.page().runJavaScript("window.potbotNativeVisible?.(true)")

    class Viewer:
        def __init__(self) -> None:
            self.closed = False
            self.input_enabled = False
            self.input_suspended = False
            self.pending: dict[Any, Any] = {}
            self.docks: dict[Any, Any] = {}
            self.events = Events(parent)
            self.events.opened.connect(self.opened)
            self.events.inputChanged.connect(self.input_changed)
            self.events.lost.connect(self.transport_lost)
            resource = QFile(":/qtwebchannel/qwebchannel.js")
            if not resource.open(QIODevice.OpenModeFlag.ReadOnly):
                raise NativeSettingsError("configuration")
            assets = ViewerAssets()
            assets.assets["native/qwebchannel.js"] = bytes(resource.readAll().data())
            resource.close()
            self.server = server_type(
                scope="Workspace " + workspace[:8] + " · " + label,
                changed=self.events.inputChanged.emit,
                lost=self.events.lost.emit,
                assets=assets,
            )
            self.profile = QWebEngineProfile(parent)
            if not self.profile.isOffTheRecord():
                raise NativeSettingsError("configuration")
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
            )
            self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.MemoryHttpCache)
            self.profile.setHttpCacheMaximumSize(32 * 1024**2)
            self.profile.downloadRequested.connect(lambda download: download.cancel())
            self.interceptor = Interceptor(self.profile)
            self.profile.setUrlRequestInterceptor(self.interceptor)
            settings = self.profile.settings()
            for name in (
                "LocalStorageEnabled",
                "JavascriptCanAccessClipboard",
                "JavascriptCanPaste",
                "LocalContentCanAccessFileUrls",
                "LocalContentCanAccessRemoteUrls",
                "PluginsEnabled",
                "FullScreenSupportEnabled",
                "ScreenCaptureEnabled",
            ):
                settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, name), False)
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
            self.hub = QWebEngineView(parent.centralWidget())
            self.hub.setGeometry(0, 0, 2, 2)
            self.bridge = Bridge(parent)
            self.channel = QWebChannel(parent)
            self.channel.registerObject("native", self.bridge)
            self.open_thread = threading.Thread(
                target=self.open, name="potbot-native-viewer-open", daemon=True
            )

        def begin(self) -> None:
            self.page = Page(self.hub, hub=True)
            self.page.setWebChannel(self.channel)
            self.hub.setPage(self.page)
            self.hub.show()
            self.page.setVisible(True)
            self.open_thread.start()

        def open(self) -> None:
            try:
                client, remote = open_stream()
                self.server.api, self.server.remote = client, remote
                if self.closed:
                    self.server.close()
                    return
                self.events.opened.emit((remote, None))
            except Exception:
                if private:
                    log.warning("Private viewer: scoped stream preparation unavailable")
                self.events.opened.emit((None, "unavailable"))

        def opened(self, response: Any) -> None:
            if self.closed:
                return
            remote, error = response
            if error or remote["guiEpoch"] != epoch:
                self.transport_lost()
                return
            self.page.setUrl(QUrl(self.server.url))

        def toggle_input(self) -> None:
            if not self.closed:
                self.server.controls.put(not self.input_enabled)

        def input_changed(self, enabled: bool) -> None:
            if self.closed:
                return
            self.input_enabled = enabled
            self.apply_input()

        def suspend_input(self, suspended: bool) -> None:
            # Local suspension never changes the upstream grant, opens a ticket,
            # or retries a mutation. Resumption is only for the same live viewer.
            if not self.closed:
                self.input_suspended = suspended
                self.apply_input()

        def apply_input(self) -> None:
            enabled = self.input_enabled and not self.input_suspended
            self.page.runJavaScript(
                "window.potbotInput?.(" + ("true" if enabled else "false") + ")"
            )
            if hasattr(parent, "input_button"):
                parent.input_button.setText("Release input" if enabled else "Enable input")

        def show_windows(self) -> None:
            if self.closed:
                raise NativeSettingsError("scope")
            for dock in self.docks.values():
                dock.show()
                dock.raise_()
                if private and dock.isFloating():
                    dock.activateWindow()

        def transport_lost(self) -> None:
            if self.closed:
                return
            if private:
                log.warning(
                    "Private viewer: stream disconnected (native windows=%d)", len(self.docks)
                )
            self.page.runJavaScript("window.potbotDisconnected?.()")
            if getattr(parent, "viewer", None) is self:
                parent.viewer = None
                parent.status.setText(
                    "Native window stream disconnected. Applications retain their original sessions. Refresh before attaching again."
                )
            self.close()
            if hasattr(parent, "controls"):
                parent.controls()

        def close(self) -> None:
            if self.closed:
                return
            self.closed = True
            self.input_enabled = False
            self.server.close()
            for dock in list(self.docks.values()):
                parent.removeDockWidget(dock)
                dock.close()
                dock.deleteLater()
            self.docks.clear()
            self.pending.clear()
            self.hub.close()
            self.hub.deleteLater()
            self.channel.deleteLater()
            self.bridge.deleteLater()
            QTimer.singleShot(0, self.profile.deleteLater)

    viewer = Viewer()
    viewer.begin()
    return viewer
