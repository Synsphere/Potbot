"""Actual offscreen Qt interaction; synthetic API records are explicitly fixtures."""

# ruff: noqa: E402

from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6", reason="Qt desktop runtime has its own required CI lane")

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDockWidget, QListWidget, QMainWindow

from potbot.desktop_settings import create_settings_widget
from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient
from potbot.desktop_settings_state import RevocationJournal
from tests.native_qt_cleanup import dispose_qt_widgets


class FixtureAPI:
    def __init__(self, workspace=None, name="Fixture model"):
        path = Path(__file__).resolve().parents[2] / "frontend/tests/fixtures/settings-http.json"
        self.wire = json.loads(path.read_text(encoding="utf-8"))
        if workspace:
            for value in self.wire.values():
                if isinstance(value, dict) and value.get("schema") == "potbot-settings/v1":
                    value["workspaceId"] = workspace
        self.wire["swarm"]["nodes"] = [
            {
                "id": "88888888-8888-4888-8888-888888888888",
                "label": "node.fixture.invalid",
                "generation": 1,
                "state": "registered",
                "sshFingerprint": "SHA256:" + "A" * 43,
                "registeredAt": "2026-11-24T21:00:00+00:00",
                "lastAuthenticatedContact": None,
                "runtimeQualified": False,
            }
        ]
        self.wire["models"]["items"][0]["name"] = name
        self.preferences = {"revision": 1, "settings": {"theme": "dark", "graphDisplay": "3d"}}
        self.calls = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.delay_models = False
        self.lose_reply = False

    def client(self, name="Home fixture"):
        return NativeSettingsClient(
            NativeConnection(
                self.wire["catalogue"]["workspaceId"],
                name,
                "http://127.0.0.1:8765",
                "fixture-native-access-" * 3,
                principal_id=self.wire["catalogue"]["principalId"],
                setup=lambda: "fixture-setup-" * 4,
            ),
            self.transport,
        )

    def transport(self, method, url, headers, body):
        resource = url.rsplit("/", 1)[-1]
        resource = "swarm" if resource == "nodes" else resource
        value = json.loads(body) if body else None
        self.calls.append((method, resource, value))
        if resource == "models" and self.delay_models:
            self.entered.set()
            assert self.release.wait(4), "test did not release delayed model read"
        if resource == "preferences":
            if method == "PUT":
                if value["revision"] != self.preferences["revision"]:
                    return 409, b"PRIVATE conflict diagnostic"
                self.preferences = {
                    "revision": value["revision"] + 1,
                    "settings": value["settings"],
                }
            return 200, json.dumps(self.preferences).encode()
        if resource == "revocations":
            requests = self.wire["swarm"]["requests"]
            if not any(row["requestId"] == value["requestId"] for row in requests):
                requests.append(
                    {
                        "requestId": value["requestId"],
                        "grantId": value["grantId"],
                        "expectedRevision": value["expectedRevision"],
                        "state": "requested",
                        "recordedAt": "2026-11-24T21:00:00+00:00",
                    }
                )
            if self.lose_reply:
                self.lose_reply = False
                raise OSError("PRIVATE simulated lost reply after commit")
            return 202, json.dumps(
                {**self.wire["catalogue"], "requestId": value["requestId"], "state": "requested"}
            ).encode()
        return 200, json.dumps(copy.deepcopy(self.wire[resource])).encode()


@pytest.fixture(scope="module")
def application():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    # Windows' offscreen QPA plugin has no automatic system font discovery.
    # Load an existing OS font into this isolated test application, never into the user profile.
    candidates = [
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/segoeui.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            identity = QFontDatabase.addApplicationFont(str(candidate))
            assert identity >= 0
            families = QFontDatabase.applicationFontFamilies(identity)
            assert families
            app.setFont(QFont(families[0], 10))
            break
    assert app.font().family()
    return app


def until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QApplication.processEvents()
        QTest.qWait(10)
    assert predicate(), "native Qt condition was not reached"


@pytest.fixture
def native(application, tmp_path):
    widgets = []

    def make(clients=None, api=None):
        api = api or FixtureAPI()
        clients = clients or [api.client()]
        widget = create_settings_widget(
            client_loader=lambda: clients,
            journal=RevocationJournal(tmp_path / "private" / "revocations"),
        )
        widget.resize(1280, 860)
        widget.show()
        widgets.append(widget)
        until(lambda: bool(widget._catalogue) and not widget._busy)
        return widget, api

    yield make
    dispose_qt_widgets(widgets)


def capture(widget, name):
    root = os.environ.get("POTBOT_NATIVE_UI_CAPTURE_DIR")
    if root:
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        QApplication.processEvents()
        assert widget.grab().save(str(path / (name + ".png")))


def test_native_widget_displays_all_settings_and_keyboard_navigation(native):
    widget, _api = native()
    assert widget.values.topLevelItemCount() == 10
    assert widget.features.topLevelItemCount() == 29
    assert widget.category.count() == 15
    widget.target.setFocus()
    QTest.keyClick(widget.target, Qt.Key.Key_Tab)
    assert widget.category.hasFocus()
    capture(widget, "native-settings-overview")


def test_native_preference_save_and_conflict_rebase_use_existing_api(native):
    widget, api = native()
    widget.open_section("appearance")
    until(lambda: widget._draft() is not None and not widget._busy)
    assert len(widget.preference_controls) == 7
    theme = widget.preference_controls["theme"]
    theme.setFocus()
    QTest.keyClick(theme, Qt.Key.Key_End)
    assert theme.currentData() == "light" and widget.save.isEnabled()
    api.preferences = {"revision": 2, "settings": {"theme": "dark", "graphDisplay": "list"}}
    QTest.mouseClick(widget.save, Qt.MouseButton.LeftButton)
    until(lambda: widget._draft().latest is not None and not widget._busy)
    assert widget.rebase.isVisible() and widget._draft().draft["theme"] == "light"
    QTest.mouseClick(widget.rebase, Qt.MouseButton.LeftButton)
    assert widget._draft().draft == {"theme": "light", "graphDisplay": "list"}
    QTest.mouseClick(widget.save, Qt.MouseButton.LeftButton)
    until(lambda: api.preferences["revision"] == 3 and not widget._busy)
    assert widget._draft().changed == []
    assert api.preferences["settings"] == {"theme": "light", "graphDisplay": "list"}
    assert "revision 3" in widget.operation.text()
    assert "#f3f7fa" in widget.styleSheet()
    capture(widget, "native-settings-appearance")


@pytest.mark.parametrize("section", ["models", "tools"])
def test_native_inventory_is_a_real_searchable_tree_with_separate_evidence(native, section):
    widget, _api = native()
    widget.open_section(section)
    until(lambda: widget._document and widget._document.get("kind") == section and not widget._busy)
    assert widget.inventory.topLevelItemCount() >= 1
    row = widget.inventory.topLevelItem(0)
    widget.inventory.setCurrentItem(row)
    assert "not evaluated" in widget.inventory_details.toPlainText()
    assert "unknown" in widget.inventory_details.toPlainText()
    widget.search.setText("no such record")
    assert row.isHidden()
    widget.search.clear()
    assert not row.isHidden()
    capture(widget, "native-settings-" + section)
    widget.resize(900, 680)
    QApplication.processEvents()
    assert widget.category.isVisible() and widget.refresh.isVisible()


def test_native_scope_switch_discards_late_read_and_preserves_home_context(native):
    home, other = FixtureAPI(name="HOME-ONLY"), FixtureAPI(str(uuid4()), "OTHER-ONLY")
    home.delay_models = True
    widget, _api = native(clients=[home.client("Home fixture"), other.client("Other fixture")])
    widget.open_section("models")
    until(home.entered.is_set)
    widget.target.setCurrentIndex(1)
    until(
        lambda: (
            widget._document
            and widget._document.get("workspaceId") == other.wire["catalogue"]["workspaceId"]
            and not widget._busy
        )
    )
    home.release.set()
    until(lambda: not widget._jobs)
    assert widget.inventory.topLevelItem(0).text(0) == "OTHER-ONLY"
    assert widget._home == home.wire["catalogue"]["workspaceId"]
    assert "Home fixture" in widget.home_label.text()


def test_native_revocation_reviews_exact_identity_and_survives_a_lost_reply(native):
    widget, api = native()
    widget.open_section("swarm")
    until(lambda: widget._document and "grants" in widget._document and not widget._busy)
    assert widget.nodes.topLevelItemCount() == 1
    widget.swarm_tabs.setCurrentIndex(2)
    widget.grants.setCurrentItem(widget.grants.topLevelItem(0))
    assert widget.revoke.isEnabled()
    QTest.mouseClick(widget.revoke, Qt.MouseButton.LeftButton)
    until(lambda: widget.review_dialog is not None and widget.review_dialog.isVisible())
    retained = dict(widget._review)
    capture(widget, "native-settings-swarm")
    capture(widget.review_dialog, "native-settings-revocation-review")
    QTest.keyClick(widget.review_dialog, Qt.Key.Key_Escape)
    assert not any(call[0] == "POST" for call in api.calls)
    QTest.mouseClick(widget.revoke, Qt.MouseButton.LeftButton)
    until(lambda: widget.review_dialog.isVisible())
    assert widget._review == retained
    api.lose_reply = True
    QTest.mouseClick(widget.review_submit, Qt.MouseButton.LeftButton)
    until(lambda: not widget._busy)
    assert "not confirmed" in widget.review_notice.text()
    assert "PRIVATE" not in widget.review_notice.text()
    assert len([call for call in api.calls if call[0] == "POST"]) == 1
    QTest.qWait(100)
    assert len([call for call in api.calls if call[0] == "POST"]) == 1
    QTest.mouseClick(widget.review_submit, Qt.MouseButton.LeftButton)
    until(lambda: widget.requests.topLevelItemCount() == 1 and not widget._busy)
    posts = [call[2] for call in api.calls if call[0] == "POST"]
    assert posts == [retained, retained]
    assert widget.requests.topLevelItem(0).text(3) == "requested"
    assert widget.grants.topLevelItem(0).text(1) == "active"
    assert "not revocation" in widget.operation.text()
    widget.swarm_tabs.setCurrentIndex(3)
    widget.requests.setCurrentItem(widget.requests.topLevelItem(0))
    assert retained["requestId"] in widget.swarm_details.toPlainText()
    assert "--confirm" in widget.swarm_details.toPlainText()
    capture(widget, "native-settings-pending-request")


def test_native_desktop_navigation_opens_qt_panels_without_a_browser(
    application, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    from potbot import desktop, desktop_approvals, desktop_settings, oneclick
    from potbot.api.native_approvals import Inbox
    from potbot.desktop_state import DesktopStatus

    monkeypatch.setattr(
        "potbot.instance.runtime_home", lambda root=None: tmp_path / "instance-leases"
    )
    settings = QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(desktop, "_workspace_layout_settings", lambda: settings)
    factory = desktop_settings.create_settings_widget
    api, starts, errors = FixtureAPI(), [], []
    monkeypatch.setattr(
        desktop_settings,
        "create_settings_widget",
        lambda parent: factory(
            parent,
            client_loader=lambda: [api.client()],
            journal=RevocationJournal(tmp_path / "private" / "revocations"),
        ),
    )
    approvals_factory = desktop_approvals.create_approvals_widget
    monkeypatch.setattr(
        desktop_approvals,
        "create_approvals_widget",
        lambda parent: approvals_factory(
            parent, client=SimpleNamespace(inventory=lambda: Inbox("fixture", (), ()))
        ),
    )
    monkeypatch.setattr(
        "potbot.desktop_approval_notification.create_review_listener", lambda parent, review: None
    )
    monkeypatch.setattr(oneclick, "start_services", lambda **args: starts.append(args) or 0)
    monkeypatch.setattr(desktop, "probe_status", lambda: DesktopStatus(False, False, False, False))

    def inspect():
        owned = None
        try:
            owned = next(
                widget
                for widget in QApplication.topLevelWidgets()
                if isinstance(widget, QMainWindow) and widget.windowTitle() == "Potbot"
            )
            nav = owned.findChild(QListWidget, "workspaceNav")
            labels = [nav.item(index).text() for index in range(nav.count())]
            assert labels == [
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
            nav.setCurrentRow(labels.index("Approvals"))
            assert owned.approvals_panel.isVisible()
            assert (
                owned.findChild(QDockWidget, "workspaceDock-approvals").widget()
                is owned.approvals_panel
            )
            assert owned.approvals_panel.refresh.isVisible()
            assert not owned.approvals_panel.approve.isEnabled()
            nav.setCurrentRow(labels.index("Tools"))
            assert owned.settings_panel.isVisible()
            assert owned.settings_panel._section == "tools"
            capture(owned, "native-desktop-settings-shell")
            nav.setCurrentRow(labels.index("Operations"))
            assert owned.operations_panel.isVisible()
            nav.setCurrentRow(labels.index("Coding"))
            assert owned.coding_panel.isVisible()
            nav.setCurrentRow(labels.index("Checked research"))
            assert owned.research_panel.isVisible() and owned.settings_panel.isVisible()
            assert owned.research_panel.start_button.isVisible()
            assert owned.research_panel.advance_button.isVisible()
            pane = owned.findChild(QDockWidget, "workspaceDock-research")
            toggle = owned.findChild(QAction, "workspaceFloat-research")
            assert pane.widget() is owned.research_panel and not pane.isFloating()
            toggle.trigger()
            assert pane.isFloating() and pane.isVisible()
            assert toggle.text() == "Redock pane"
            owned.findChild(QAction, "workspaceDock-research-left").trigger()
            assert not pane.isFloating()
            assert owned.dockWidgetArea(pane) == Qt.DockWidgetArea.LeftDockWidgetArea
            pane.close()
            assert owned.isVisible() and not pane.isVisible()
            pane.toggleViewAction().trigger()
            assert pane.isVisible() and pane.widget() is owned.research_panel
            toggle.trigger()
            capture(owned, "native-desktop-dock-layout")
            owned.close()
            assert not pane.isVisible()
        except Exception as error:
            errors.append(error)
        finally:
            if owned:
                dispose_qt_widgets([owned])
            application.quit()

    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(application.quit)
    timer.start(6000)
    QTimer.singleShot(200, inspect)
    assert desktop.main() == 0
    timer.stop()
    assert not errors, errors
    assert len(starts) == 1
    assert starts[0]["open_browser"] is False
    assert isinstance(starts[0]["stop_event"], threading.Event)

    def inspect_restored():
        owned = None
        try:
            owned = next(
                widget
                for widget in QApplication.topLevelWidgets()
                if isinstance(widget, QMainWindow) and widget.windowTitle() == "Potbot"
            )
            pane = owned.findChild(QDockWidget, "workspaceDock-research")
            assert pane.isFloating() and pane.isVisible()
            assert owned.findChild(QAction, "workspaceFloat-research").text() == "Redock pane"
            owned.findChild(QAction, "resetWorkspaceDockLayout").trigger()
            assert not pane.isFloating() and not pane.isVisible()
            assert owned.findChild(QDockWidget, "workspaceDock-navigation").isVisible()
            assert not settings.contains(desktop._DOCK_LAYOUT_KEY)
        except Exception as error:
            errors.append(error)
        finally:
            if owned:
                dispose_qt_widgets([owned])
            application.quit()

    timer.start(6000)
    QTimer.singleShot(200, inspect_restored)
    assert desktop.main() == 0
    timer.stop()
    assert not errors, errors


@pytest.mark.parametrize("section", ["models", "tools"])
def test_native_metadata_filters_and_details_use_real_bounded_files(native, tmp_path, section):
    from potbot.tools.local_inventory import InventoryProfile, inspect_local

    project = tmp_path / "metadata-fixture"
    (project / "models").mkdir(parents=True)
    (project / "packages/fixture.dist-info").mkdir(parents=True)
    (project / "models/a.safetensors").write_bytes(b"Synthetic fixture; not weights")
    (project / "models/config.json").write_text(
        json.dumps(
            {
                "model_type": "fixture",
                "architectures": ["FixtureForCausalLM"],
                "max_position_embeddings": 8192,
            }
        )
    )
    (project / "models/model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"a": "a.safetensors", "b": "missing.safetensors"}})
    )
    (project / "packages/fixture.dist-info/METADATA").write_text(
        "Name: fixture-tool\nVersion: 1.0\nRequires-Python: >=3.12\nRequires-Dist: fixture-dependency>=1\n\nPRIVATE DESCRIPTION"
    )
    (project / "packages/fixture.dist-info/entry_points.txt").write_text(
        "[console_scripts]\nfixture-command=private.module:PRIVATE_TARGET\n[gui_scripts]\nfixture-window=private.gui:PRIVATE_TARGET\n"
    )
    api = FixtureAPI()
    profile = InventoryProfile(
        UUID(api.wire["catalogue"]["workspaceId"]),
        project,
        "Metadata fixture node",
        ("models",),
        ("packages",),
    )
    inspected = inspect_local(profile, section)
    api.wire[section]["local"] = {key: value for key, value in inspected.items() if key != "items"}
    api.wire[section]["items"] = inspected["items"]
    widget, _api = native(api=api)
    widget.open_section(section)
    until(lambda: widget._document and widget._document.get("kind") == section and not widget._busy)
    row = widget.inventory.topLevelItem(0)
    widget.inventory.setCurrentItem(row)
    view = widget.inventory_details.toPlainText()
    assert "PRIVATE" not in view and str(project) not in view
    if section == "models":
        assert "FixtureForCausalLM" in view and "1 of 2" in view
        assert "missing.safetensors" in view
        widget.inventory_facet.setCurrentIndex(widget.inventory_facet.findData("incomplete"))
        assert not row.isHidden()
        widget.search.setText("fixtureforcausallm")
        assert not row.isHidden()
    else:
        assert "fixture-dependency" in view and "fixture-command" in view
        widget.inventory_facet.setCurrentIndex(widget.inventory_facet.findData("console"))
        widget.search.setText("fixture-command")
        assert not row.isHidden()
        assert "not been checked" in view
    widget.search.setText("no such metadata")
    assert row.isHidden() and widget.inventory_details.toPlainText() == ""
    widget.search.clear()
    assert not row.isHidden() and widget.inventory_details.toPlainText()
    capture(widget, "native-inventory-details-" + section)
    assert not any(method != "GET" for method, _resource, _value in api.calls)


def test_native_owned_widgets_are_destroyed_on_the_gui_thread(application, tmp_path):
    from shiboken6 import isValid

    api = FixtureAPI()
    widget = create_settings_widget(
        client_loader=lambda: [api.client()],
        journal=RevocationJournal(tmp_path / "private/revocations"),
    )
    widget.show()
    until(lambda: widget._catalogue and not widget._busy)
    destroyed_on = []
    widget.destroyed.connect(lambda _object: destroyed_on.append(threading.get_ident()))
    dispose_qt_widgets([widget])
    assert not isValid(widget)
    assert destroyed_on == [threading.get_ident()]


def inventory_setup_fixture(monkeypatch, tmp_path, api):
    from potbot import service

    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setenv("POTBOT_CREDENTIAL_PROFILE", "default")
    config = service.ServiceConfig(
        api.wire["catalogue"]["workspaceId"],
        api.wire["catalogue"]["principalId"],
        str(tmp_path / "providers.json"),
        workflow_revalidation=True,
    )
    service._atomic_configuration(config)
    project = tmp_path / "project-fixture"
    (project / "models").mkdir(parents=True)
    (project / "packages").mkdir()
    profile = tmp_path / "inventory-fixture.json"
    profile.write_text(
        json.dumps(
            {
                "schema": "potbot-local-inventory/v1",
                "workspace_id": config.workspace_id,
                "project_root": str(project),
                "node_label": "Explicit temporary fixture",
                "model_roots": ["models"],
                "tool_roots": ["packages"],
            }
        )
    )
    return service, config, profile


@pytest.mark.parametrize("section", ["models", "tools"])
def test_native_inventory_profile_review_save_and_disable(native, monkeypatch, tmp_path, section):
    api = FixtureAPI()
    service, config, profile = inventory_setup_fixture(monkeypatch, tmp_path, api)
    widget, _ = native(api=api)
    widget.open_section(section)
    until(lambda: widget._document and widget._document.get("kind") == section and not widget._busy)
    original = service.config_path().read_bytes()
    QTest.mouseClick(widget.configure_inventory, Qt.MouseButton.LeftButton)
    dialog = widget.inventory_configuration_dialog
    assert dialog.isVisible() and not dialog.save.isEnabled()
    assert not widget.target.isEnabled()
    dialog.path.setText(str(profile))
    QTest.mouseClick(dialog.preview, Qt.MouseButton.LeftButton)
    assert dialog.selection and "Explicit temporary fixture" in dialog.details.toPlainText()
    assert service.config_path().read_bytes() == original
    assert not dialog.save.isEnabled()
    dialog.confirm.setChecked(True)
    assert dialog.save.isEnabled()
    capture(dialog, "native-inventory-configuration")
    QTest.mouseClick(dialog.save, Qt.MouseButton.LeftButton)
    assert not dialog.isVisible() and widget.target.isEnabled()
    saved = service.ServiceConfig.load(service.config_path())
    assert saved.inventory_profile is not None
    assert Path(saved.inventory_profile) == profile.resolve()
    assert service.replace(saved, inventory_profile=None) == config
    assert "next service start" in widget.operation.text()
    assert all(method == "GET" for method, _, _ in api.calls)
    QTest.mouseClick(widget.configure_inventory, Qt.MouseButton.LeftButton)
    dialog = widget.inventory_configuration_dialog
    assert Path(dialog.path.text()) == profile.resolve()
    dialog.disable.setChecked(True)
    QTest.mouseClick(dialog.preview, Qt.MouseButton.LeftButton)
    assert dialog.selection["profile"] is None
    dialog.confirm.setChecked(True)
    QTest.mouseClick(dialog.save, Qt.MouseButton.LeftButton)
    assert service.ServiceConfig.load(service.config_path()) == config


def test_native_inventory_profile_edit_cancel_and_stale_save_preserve_configuration(
    native, monkeypatch, tmp_path
):
    api = FixtureAPI()
    service, config, profile = inventory_setup_fixture(monkeypatch, tmp_path, api)
    widget, _ = native(api=api)
    widget.open_section("models")
    until(
        lambda: widget._document and widget._document.get("kind") == "models" and not widget._busy
    )
    original = service.config_path().read_bytes()
    QTest.mouseClick(widget.configure_inventory, Qt.MouseButton.LeftButton)
    dialog = widget.inventory_configuration_dialog
    dialog.path.setText(str(profile))
    QTest.mouseClick(dialog.preview, Qt.MouseButton.LeftButton)
    dialog.confirm.setChecked(True)
    dialog.path.setText(str(profile) + ".missing")
    assert dialog.selection is None and not dialog.save.isEnabled()
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert service.config_path().read_bytes() == original and widget.target.isEnabled()
    QTest.mouseClick(widget.configure_inventory, Qt.MouseButton.LeftButton)
    dialog = widget.inventory_configuration_dialog
    dialog.path.setText(str(profile))
    QTest.mouseClick(dialog.preview, Qt.MouseButton.LeftButton)
    dialog.confirm.setChecked(True)
    service._atomic_configuration(service.replace(config, log_content=True))
    changed = service.config_path().read_bytes()
    QTest.mouseClick(dialog.save, Qt.MouseButton.LeftButton)
    assert dialog.isVisible() and dialog.selection is None
    assert "not confirmed" in dialog.notice.text()
    assert service.config_path().read_bytes() == changed
    QTest.keyClick(dialog, Qt.Key.Key_Escape)


def test_remote_inspection_does_not_offer_local_inventory_configuration(native):
    home, other = FixtureAPI(), FixtureAPI(str(uuid4()))
    widget, _ = native(clients=[home.client(), other.client("Other workspace")])
    widget.open_section("tools")
    until(lambda: widget._document and widget._document.get("kind") == "tools" and not widget._busy)
    widget.target.setCurrentIndex(1)
    until(lambda: widget._principal and not widget._busy)
    assert not widget.configure_inventory.isEnabled()
