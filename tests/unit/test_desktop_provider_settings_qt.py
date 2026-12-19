"""Actual native provider-form interaction against an in-memory scoped API."""

# ruff: noqa: E402

from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from potbot.desktop_provider_settings import create_provider_dialog
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.unit.test_desktop_provider_client import ProviderFixture


def wait(application, predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        application.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Native provider UI did not finish its bounded operation")


@pytest.fixture(scope="module")
def application():
    application = QApplication.instance() or QApplication([])
    application.setQuitOnLastWindowClosed(False)
    return application


@pytest.fixture
def native_dialog(application):
    fixture = ProviderFixture()
    dialog = create_provider_dialog(None, fixture.client(), fixture.scope["principalId"])
    dialog.show()
    wait(application, lambda: dialog._catalog is not None and not dialog._busy)
    yield application, fixture, dialog
    dialog.pool.waitForDone(5000)
    dialog.reject()
    dispose_qt_widgets([dialog])


def test_native_schema_fields_save_and_clear_new_credentials(native_dialog, monkeypatch):
    application, fixture, dialog = native_dialog
    dialog.search.setText("cloudflare")
    assert dialog.routes.topLevelItemCount() == 1
    assert set(dialog._fields) == {"api_key", "account_id"}
    assert dialog._fields["api_key"].echoMode() == QLineEdit.EchoMode.Password
    dialog._fields["api_key"].setText("fixture-private-token")
    dialog._fields["account_id"].setText("fixture-account")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.save.click()
    assert dialog._fields["api_key"].text() == ""
    wait(application, lambda: not dialog._busy)
    assert fixture.secrets["cloudflare"] == "fixture-private-token"
    assert dialog._fields["account_id"].text() == "fixture-account"
    assert "fixture-private-token" not in dialog.details.toPlainText()
    assert "saved" in dialog.notice.text().lower()
    assert dialog.remove.isEnabled()


def test_native_oauth_and_external_routes_have_appropriate_fields_and_actions(native_dialog):
    _application, _fixture, dialog = native_dialog
    dialog.access.setCurrentIndex(dialog.access.findData("mcp"))
    assert dialog.routes.topLevelItemCount() == 1
    assert dialog._fields["api_key"].accessibleName() == "OAuth access token"
    assert "Eligible Studio credits" in dialog.details.toPlainText()
    assert "Download limits" in dialog.details.toPlainText()
    assert dialog.discover.isHidden()
    dialog.access.setCurrentIndex(dialog.access.findData("web"))
    assert dialog.routes.topLevelItemCount() == 1
    assert not dialog._fields
    assert not dialog.save.isEnabled()
    assert not dialog.remove.isEnabled()
    assert dialog.documentation.isEnabled()


def test_native_local_endpoint_does_not_require_secret_and_filters_clear_secret_entry(
    native_dialog, monkeypatch
):
    application, fixture, dialog = native_dialog
    dialog.search.setText("cloudflare")
    dialog._fields["api_key"].setText("discard-on-selection")
    dialog.search.setText("ollama-local")
    assert dialog._fields["api_key"].text() == ""
    dialog._fields["endpoint_url"].setText("http://127.0.0.1:11434")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.save.click()
    wait(application, lambda: not dialog._busy)
    sent = [call[3] for call in fixture.calls if call[0] == "PUT"]
    assert sent == [
        {"values": {"endpoint_url": "http://127.0.0.1:11434"}, "confirm": True, "replace": False}
    ]
    assert "ollama-local" not in fixture.secrets


def test_native_requires_public_configuration_repair_before_credential_removal(
    native_dialog, monkeypatch
):
    application, fixture, dialog = native_dialog
    fixture.catalog["providers"][0].update(
        status="invalid_configuration",
        source="native_vault",
        credentialConfigured=True,
        configured=False,
        configuration={},
    )
    fixture.secrets["cloudflare"] = "fixture-existing-token"
    dialog.reload()
    wait(application, lambda: not dialog._busy)
    dialog.search.setText("cloudflare")
    assert dialog.save.isEnabled()
    assert not dialog.remove.isEnabled()
    assert (
        "Repair public configuration before removing the credential."
        in dialog.details.toPlainText()
    )
    dialog._fields["account_id"].setText("repaired-account")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.save.click()
    wait(application, lambda: not dialog._busy)
    assert dialog.remove.isEnabled()
    assert fixture.secrets["cloudflare"] == "fixture-existing-token"
    submitted = [call[3] for call in fixture.calls if call[0] == "PUT"]
    assert submitted == [
        {"values": {"account_id": "repaired-account"}, "confirm": True, "replace": True}
    ]
