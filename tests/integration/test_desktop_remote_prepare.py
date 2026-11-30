"""Actual native Qt -> HTTP -> protected SQL progress; remote work is a fixture."""

# ruff: noqa: E402
import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6", reason="Preparation has a required native PostgreSQL CI lane")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from potbot.desktop_provisioning import create_provisioning_dialog
from potbot.desktop_provisioning_state import PlanningJournal
from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient
from tests.integration.test_live_controls import SETUP, TOKEN, client_for
from tests.integration.test_remote_provisioning import operator_for
from tests.integration.test_remote_workspaces import _owners
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.unit.test_desktop_provisioning_qt import fill_machine
from tests.unit.test_desktop_settings_qt import capture, until
from tests.unit.test_remote_planning import planning_input

pytestmark = pytest.mark.postgres


def test_native_ssh_request_review_prepare_and_readback_use_real_http_sql(app_env, tmp_path):
    _owners(app_env)
    http = client_for(app_env)
    exchanges = []

    def transport(method, url, headers, body):
        response = http.request(method, url, headers=headers, content=body)
        exchanges.append(
            {"method": method, "path": response.request.url.path, "status": response.status_code}
        )
        return response.status_code, response.content

    client = NativeSettingsClient(
        NativeConnection(
            str(app_env.context.workspace_id),
            "Disposable SQL fixture",
            "http://127.0.0.1:8765",
            TOKEN,
            principal_id=str(app_env.context.principal_id),
            setup=lambda: SETUP,
        ),
        transport,
    )
    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    dialog = create_provisioning_dialog(
        None,
        client,
        str(app_env.context.principal_id),
        journal=PlanningJournal(tmp_path / "private/planning"),
    )
    dialog.show()
    try:
        until(lambda: dialog.saved.count() and not dialog._busy)
        fill_machine(dialog)
        QTest.mouseClick(dialog.inspect_button, Qt.MouseButton.LeftButton)
        until(lambda: dialog._progress and not dialog._busy)
        operator = operator_for(app_env)
        inspected = operator.process(dialog._remote_review["requestId"])
        assert inspected["state"] == "inspected"
        QTest.mouseClick(dialog.refresh_request, Qt.MouseButton.LeftButton)
        until(lambda: dialog._inspection and not dialog._busy)
        dialog._step(1)
        for pin in planning_input()["releases"]:
            for key, field in dialog.releases[pin["component"]].items():
                field.setText(pin[key])
        QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
        until(lambda: dialog._preview and not dialog._busy)
        QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
        dialog.prepare_confirm.setChecked(True)
        QTest.mouseClick(dialog.prepare_button, Qt.MouseButton.LeftButton)
        until(
            lambda: (
                dialog._progress
                and dialog._progress["review"]["action"] == "prepare"
                and not dialog._busy
            )
        )
        operator.ssh.original = dialog._remote_review
        result = operator.process(dialog._remote_review["requestId"])
        assert result["state"] == "prepared", result["reason"]
        QTest.mouseClick(dialog.refresh_request, Qt.MouseButton.LeftButton)
        until(lambda: dialog._progress["state"] == "prepared" and not dialog._busy)
        until(lambda: not dialog._connection_busy)
        assert dialog._progress == result and dialog.step_buttons[4].isEnabled()
        assert not dialog.step_buttons[5].isEnabled()
        capture(dialog, "native-postgres-remote-prepared")
        from pathlib import Path

        output = Path("artifacts/remote-prepare/native-http-sql.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "fixture": "Actual Qt/HTTP/PostgreSQL; synthetic SSH execution and packages",
                    "progress": result,
                    "exchanges": exchanges,
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        dispose_qt_widgets([dialog])
        http.close()
