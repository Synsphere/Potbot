"""Real Qt planning interactions; supplied host and API records are fixtures."""

# ruff: noqa: E402
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6", reason="Native provisioning has a required Qt CI lane")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from potbot.desktop_provisioning import create_provisioning_dialog
from potbot.desktop_provisioning_state import PlanningJournal
from potbot.desktop_settings import create_settings_widget, native_stylesheet
from potbot.desktop_settings_state import RevocationJournal
from potbot.domain.auth import WorkspaceContext
from potbot.tools.remote_planning import public_uuid, scoped_preview
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.unit.test_desktop_settings_qt import FixtureAPI, capture, until
from tests.unit.test_desktop_settings_qt import application as application
from tests.unit.test_remote_planning import planning_input


class PlanningAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.delay_preview = False
        self.fail_preview = False

    def transport(self, method, url, headers, body):
        if not url.endswith("/provisioning/preview"):
            return super().transport(method, url, headers, body)
        value = json.loads(body)
        self.calls.append((method, "preview", value))
        if self.delay_preview:
            self.entered.set()
            assert self.release.wait(4)
        if self.fail_preview:
            self.fail_preview = False
            return 503, b"PRIVATE upstream diagnostic"
        context = WorkspaceContext(
            public_uuid(self.wire["catalogue"]["workspaceId"]),
            public_uuid(self.wire["catalogue"]["principalId"]),
        )
        return 200, json.dumps(scoped_preview(context, value)).encode()


def fill_machine(dialog):
    value = planning_input()
    for key, field in dialog.fields.items():
        field.setText(value["node"][key])


def fill_workspace(dialog, tmp_path):
    value = planning_input()
    dialog.root.setText("/srv/potbot/review-fixture")
    path = tmp_path / "public-host-observation.json"
    path.write_text(json.dumps(value["observation"]), encoding="utf-8")
    dialog.set_observation(path)
    for release in value["releases"]:
        for key, field in dialog.releases[release["component"]].items():
            field.setText(release[key])


@pytest.fixture
def workbench(application, tmp_path):
    widgets = []
    api = PlanningAPI()
    journal = PlanningJournal(tmp_path / "private/planning")

    def make():
        dialog = create_provisioning_dialog(
            None, api.client(), api.wire["catalogue"]["principalId"], journal=journal
        )
        dialog.setStyleSheet(native_stylesheet("dark"))
        dialog.show()
        widgets.append(dialog)
        until(lambda: dialog.saved.count() and not dialog._busy)
        return dialog

    yield make, api, journal
    dispose_qt_widgets(widgets)


def test_native_machine_workspace_review_save_and_restart_keep_original_selection(
    workbench, tmp_path
):
    make, api, _journal = workbench
    dialog = make()
    fill_machine(dialog)
    capture(dialog, "native-remote-machine")
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    assert dialog.pages.currentIndex() == 1
    fill_workspace(dialog, tmp_path)
    capture(dialog, "native-remote-workspace")
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: dialog._preview and not dialog._busy)
    assert dialog.pages.currentIndex() == 2
    assert "Prepare remains unavailable" in dialog.compatibility.text()
    assert dialog.resources.topLevelItemCount() == 20
    assert all(not button.isEnabled() for button in dialog.step_buttons[3:])
    assert "Tools: unavailable" in dialog.gates.toPlainText()
    assert "authenticated SSH" in dialog.gates.toPlainText()
    capture(dialog, "native-remote-review")
    selected = json.loads(json.dumps(dialog._input))
    fingerprint = dialog.fingerprint.text()
    QTest.mouseClick(dialog.save, Qt.MouseButton.LeftButton)
    until(lambda: dialog._saved and not dialog._busy)
    exported = tmp_path / "export.json"
    dialog.export_input(exported)
    assert json.loads(exported.read_bytes()) == selected
    from potbot.api.remote_workspaces_cli import plan_from_file

    assert plan_from_file(exported)["manifest_sha256"] == fingerprint
    dialog.reject()
    calls = len(api.calls)
    resumed = make()
    QTest.mouseClick(resumed.resume, Qt.MouseButton.LeftButton)
    assert resumed._node_id == selected["node"]["id"]
    assert resumed._target_id == selected["target_workspace_id"]
    assert resumed._preview is None and not resumed.save.isEnabled()
    assert len(api.calls) == calls
    QTest.mouseClick(resumed.next, Qt.MouseButton.LeftButton)
    QTest.mouseClick(resumed.next, Qt.MouseButton.LeftButton)
    until(lambda: resumed._preview and not resumed._busy)
    assert resumed.fingerprint.text() == fingerprint
    assert [call[2] for call in api.calls if call[0] == "POST"] == [selected, selected]


def test_native_bad_host_pin_blocks_planning_and_edit_invalidates_review(workbench, tmp_path):
    make, api, _journal = workbench
    dialog = make()
    fill_machine(dialog)
    dialog.fields["ssh_fingerprint"].setText("SHA256:wrong")
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    assert dialog.pages.currentIndex() == 0
    assert not api.calls
    fill_machine(dialog)
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    fill_workspace(dialog, tmp_path)
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: dialog._preview and not dialog._busy)
    QTest.mouseClick(dialog.back, Qt.MouseButton.LeftButton)
    dialog.root.setFocus()
    QTest.keyClick(dialog.root, Qt.Key.Key_End)
    QTest.keyClicks(dialog.root, "-changed")
    assert dialog._preview is None and not dialog.save.isEnabled()
    assert not dialog.fingerprint.text()
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: dialog._preview and not dialog._busy)
    assert dialog._input["project_root"].endswith("-changed")


def test_native_failure_retains_selection_and_never_automatically_retries(workbench, tmp_path):
    make, api, _journal = workbench
    dialog = make()
    fill_machine(dialog)
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    fill_workspace(dialog, tmp_path)
    api.fail_preview = True
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: not dialog._busy)
    assert dialog._preview is None
    assert "PRIVATE" not in dialog.notice.text()
    assert dialog.root.text() == "/srv/potbot/review-fixture"
    QTest.qWait(100)
    assert len([call for call in api.calls if call[0] == "POST"]) == 1
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: dialog._preview and not dialog._busy)
    assert len([call for call in api.calls if call[0] == "POST"]) == 2


def test_native_scope_invalidation_discards_late_preview(workbench, tmp_path):
    make, api, journal = workbench
    dialog = make()
    fill_machine(dialog)
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    fill_workspace(dialog, tmp_path)
    api.delay_preview = True
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(api.entered.is_set)
    dialog.invalidate_scope()
    api.release.set()
    until(lambda: not dialog._jobs)
    assert dialog._preview is None and not dialog.isVisible()
    assert not journal.storage.directory.exists()


def test_native_swarm_opens_provisioning_without_changing_home(application, tmp_path):
    api = PlanningAPI()
    widget = create_settings_widget(
        client_loader=lambda: [api.client()],
        journal=RevocationJournal(tmp_path / "private/revocations"),
    )
    widget.show()
    try:
        until(lambda: widget._catalogue and not widget._busy)
        widget.open_section("swarm")
        until(lambda: widget._document and "nodes" in widget._document and not widget._busy)
        home = widget._home
        QTest.mouseClick(widget.remote_setup, Qt.MouseButton.LeftButton)
        until(
            lambda: (
                widget.provisioning_dialog.saved.count() and not widget.provisioning_dialog._busy
            )
        )
        assert widget.provisioning_dialog.isVisible() and widget._home == home
        assert not widget.target.isEnabled()
        widget.provisioning_dialog.reject()
        assert widget.target.isEnabled() and widget._home == home
        assert not any(call[0] == "POST" for call in api.calls)
    finally:
        dispose_qt_widgets([widget])
