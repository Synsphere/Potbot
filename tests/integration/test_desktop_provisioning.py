"""Native planning -> actual scoped HTTP -> disposable PostgreSQL membership."""

# ruff: noqa: E402
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6", reason="Provisioning has a required native PostgreSQL lane")

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from potbot.api.ui_resources import register_ui_routes
from potbot.api.ui_settings import register_settings_routes
from potbot.desktop_settings import create_settings_widget
from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient
from potbot.desktop_settings_state import RevocationJournal
from potbot.domain.errors import DomainError, InvalidInputError, ScopeDeniedError
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.unit.test_desktop_provisioning_qt import fill_machine, fill_workspace
from tests.unit.test_desktop_settings_qt import until

pytestmark = pytest.mark.postgres


def test_native_provisioning_review_uses_real_http_scope_without_registering_or_applying(
    app_env, tmp_path
):
    token = "native-planning-fixture-" * 3
    origin = "http://127.0.0.1:3100"
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def errors(_request, error):
        return JSONResponse(
            {"error": error.code.value},
            status_code=400 if isinstance(error, InvalidInputError) else 403,
        )

    def authenticate(value):
        if value != "Bearer " + token:
            raise ScopeDeniedError("No scope")
        return app_env.context

    register_ui_routes(app, app_env.db, authenticate, (origin,))
    register_settings_routes(
        app, app_env.db, authenticate, (origin,), app_env.context.workspace_id, None
    )
    http = TestClient(app)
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
            "Disposable planning fixture",
            "http://127.0.0.1:8765",
            token,
            origin,
            str(app_env.context.principal_id),
        ),
        transport,
    )
    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    tables = ("remote_nodes", "native_workspace_deployments", "remote_provisioning_attempts")

    def counts():
        with app_env.db.transaction(app_env.context) as connection:
            return {
                table: connection.execute("SELECT count(*) AS total FROM " + table).fetchone()[
                    "total"
                ]
                for table in tables
            }

    original = counts()
    widget = create_settings_widget(
        client_loader=lambda: [client], journal=RevocationJournal(tmp_path / "private/revocations")
    )
    widget.show()
    try:
        until(lambda: widget._catalogue and not widget._busy)
        widget.open_section("swarm")
        until(lambda: widget._document and "nodes" in widget._document and not widget._busy)
        QTest.mouseClick(widget.remote_setup, Qt.MouseButton.LeftButton)
        dialog = widget.provisioning_dialog
        until(lambda: dialog.saved.count() and not dialog._busy)
        fill_machine(dialog)
        QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
        fill_workspace(dialog, tmp_path)
        QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
        until(lambda: dialog._preview and not dialog._busy)
        result = dialog._preview
        assert result["workspaceId"] == str(app_env.context.workspace_id)
        assert result["principalId"] == str(app_env.context.principal_id)
        assert result["plan"]["manifest"]["observation_source"] == "supplied_host_facts"
        assert result["plan"]["manifest"]["apply_available"] is False
        assert not any(result["plan"]["manifest"]["capability_readiness"].values())
        QTest.mouseClick(dialog.save, Qt.MouseButton.LeftButton)
        until(lambda: dialog._saved and not dialog._busy)
        assert counts() == original
        assert [row for row in exchanges if row["method"] != "GET"] == [
            {"method": "POST", "path": "/v1/ui/swarm/provisioning/preview", "status": 200}
        ]
        assert all(not button.isEnabled() for button in dialog.step_buttons[3:])
        if os.environ.get("POTBOT_NATIVE_UI_CAPTURE_DIR"):
            captures = Path(os.environ["POTBOT_NATIVE_UI_CAPTURE_DIR"])
            captures.mkdir(parents=True, exist_ok=True)
            assert dialog.grab().save(str(captures / "native-postgres-provisioning-review.png"))
        output = Path("artifacts/native-settings/postgres-provisioning-http.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "fixture": "Actual Qt/HTTP/disposable PostgreSQL; supplied public host facts; no remote machine contacted",
                    "workspaceId": result["workspaceId"],
                    "principalId": result["principalId"],
                    "manifestSha256": result["plan"]["manifest_sha256"],
                    "applyAvailable": False,
                    "capabilityReadiness": result["plan"]["manifest"]["capability_readiness"],
                    "before": original,
                    "after": counts(),
                    "exchanges": exchanges,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    finally:
        dispose_qt_widgets([widget])
        http.close()
