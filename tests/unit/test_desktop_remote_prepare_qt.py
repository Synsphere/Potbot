"""Real Qt controls with synthetic native receipts, no real host mutation."""

# ruff: noqa: E402
import copy
import json
import os
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6", reason="Native preparation has a required Qt CI lane")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from potbot.desktop_provisioning import create_provisioning_dialog
from potbot.desktop_provisioning_state import PlanningJournal
from potbot.desktop_settings import native_stylesheet
from potbot.domain.serialization import content_hash
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.remote_provisioning_fixtures import inspection_receipt, prepared_receipt, progress
from tests.unit.test_desktop_provisioning_qt import PlanningAPI, fill_machine
from tests.unit.test_desktop_settings_qt import application as application
from tests.unit.test_desktop_settings_qt import capture, until
from tests.unit.test_remote_planning import planning_input


class PreparationAPI(PlanningAPI):
    def __init__(self):
        super().__init__()
        self.records = {}
        self.lose_post = False
        self.before_post = lambda value: None

    def transport(self, method, url, headers, body):
        if "/provisioning/requests" not in url:
            return super().transport(method, url, headers, body)
        value = json.loads(body) if body else None
        self.calls.append((method, "remote_requests", copy.deepcopy(value)))
        if method == "POST":
            self.before_post(value)
            assert headers["X-Potbot-Setup-Token"] == "fixture-setup-" * 4
            if value["requestId"] not in self.records:
                if value["action"] in {"reconcile", "resume"}:
                    source = self.records[value["sourceRequestId"]]
                    self.records[value["requestId"]] = {
                        **source,
                        "requestId": value["requestId"],
                        "review": value,
                        "reviewSha256": content_hash(value),
                        "state": "requested",
                        "receipt": None,
                        "receiptSha256": None,
                    }
                else:
                    self.records[value["requestId"]] = progress(value)
            if self.lose_post:
                self.lose_post = False
                return 503, b"PRIVATE upstream diagnostic"
            return 202, json.dumps(self.records[value["requestId"]]).encode()
        assert method == "GET" and "X-Potbot-Setup-Token" not in headers
        return 200, json.dumps(self.records[url.rsplit("/", 1)[1]]).encode()


@pytest.fixture
def preparation_workbench(application, tmp_path):
    api = PreparationAPI()
    journal = PlanningJournal(tmp_path / "private/planning")
    widgets = []

    def make():
        dialog = create_provisioning_dialog(
            None, api.client(), api.wire["catalogue"]["principalId"], journal=journal
        )
        dialog.setStyleSheet(native_stylesheet("dark"))
        dialog.show()
        widgets.append(dialog)
        until(lambda: dialog.saved.count() and not dialog._busy)
        return dialog

    yield make, api
    dispose_qt_widgets(widgets)


def authenticated_inspection(dialog, api):
    fill_machine(dialog)

    def retained_before_post(value):
        assert value in dialog.remote_journal.load(
            api.wire["catalogue"]["workspaceId"], api.wire["catalogue"]["principalId"]
        )

    api.before_post = retained_before_post
    QTest.mouseClick(dialog.inspect_button, Qt.MouseButton.LeftButton)
    until(lambda: dialog._progress and not dialog._busy)
    value = dialog._remote_review
    assert value["action"] == "inspect"
    api.records[value["requestId"]] = progress(value, "inspected", inspection_receipt(value))
    QTest.mouseClick(dialog.refresh_request, Qt.MouseButton.LeftButton)
    until(lambda: dialog._inspection and not dialog._busy)
    assert dialog._facts == dialog._inspection["receipt"]["observation"]
    capture(dialog, "native-remote-authenticated-inspection")
    return value


def review_preparation(dialog, api):
    authenticated_inspection(dialog, api)
    dialog._step(1)
    for release in planning_input()["releases"]:
        for key, field in dialog.releases[release["component"]].items():
            field.setText(release[key])
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    until(lambda: dialog._preview and not dialog._busy)
    assert dialog.pages.currentIndex() == 2 and dialog.next.isEnabled()
    QTest.mouseClick(dialog.next, Qt.MouseButton.LeftButton)
    assert dialog.pages.currentIndex() == 3


def test_native_authenticated_inspection_then_reviewed_prepare_and_restart(preparation_workbench):
    make, api = preparation_workbench
    dialog = make()
    review_preparation(dialog, api)
    assert not dialog.prepare_button.isEnabled()
    assert len([c for c in api.calls if c[0] == "POST" and c[1] == "remote_requests"]) == 1
    dialog.prepare_confirm.setChecked(True)
    QTest.mouseClick(dialog.prepare_button, Qt.MouseButton.LeftButton)
    until(
        lambda: (
            dialog._progress
            and dialog._progress["review"]["action"] == "prepare"
            and not dialog._busy
        )
    )
    selected = dialog._remote_review
    attempt = str(uuid4())
    api.records[selected["requestId"]] = progress(
        selected, "prepared", prepared_receipt(selected, attempt=attempt)
    )
    QTest.mouseClick(dialog.refresh_request, Qt.MouseButton.LeftButton)
    until(lambda: dialog._progress["state"] == "prepared" and not dialog._busy)
    assert attempt in dialog.progress_text.toPlainText()
    assert "enrollment required" in dialog.notice.text()
    until(lambda: not dialog._connection_busy)
    assert dialog.step_buttons[4].isEnabled()
    assert not dialog.step_buttons[5].isEnabled()
    assert not dialog.prepare_button.isEnabled()
    capture(dialog, "native-remote-bootstrap-prepared")
    dialog.reject()
    calls = len(api.calls)
    restored = make()
    assert len(api.calls) == calls
    index = next(
        i
        for i, row in enumerate(restored._remote_saved)
        if row["requestId"] == selected["requestId"]
    )
    restored.remote_saved.setCurrentIndex(index)
    QTest.mouseClick(restored.restore_request, Qt.MouseButton.LeftButton)
    assert len(api.calls) == calls and restored._remote_review == selected
    QTest.mouseClick(restored.refresh_request, Qt.MouseButton.LeftButton)
    until(lambda: restored._progress and not restored._busy)
    assert restored._progress["receipt"]["attemptId"] == attempt
    assert not any(call[0] == "POST" for call in api.calls[calls:])


def test_native_lost_submission_keeps_original_id_and_requires_explicit_retry(
    preparation_workbench,
):
    make, api = preparation_workbench
    dialog = make()
    fill_machine(dialog)
    api.lose_post = True
    QTest.mouseClick(dialog.inspect_button, Qt.MouseButton.LeftButton)
    until(lambda: not dialog._busy and "original request" in dialog.progress_text.toPlainText())
    original = copy.deepcopy(dialog._remote_review)
    assert dialog._progress is None and dialog.retry_request.isEnabled()
    QTest.qWait(80)
    assert len([c for c in api.calls if c[0] == "POST"]) == 1
    assert "PRIVATE" not in dialog.notice.text()
    QTest.mouseClick(dialog.retry_request, Qt.MouseButton.LeftButton)
    until(lambda: dialog._progress and not dialog._busy)
    assert [c[2] for c in api.calls if c[0] == "POST"] == [original, original]
    assert len(api.records) == 1


def test_native_changed_root_or_expired_inspection_cannot_enable_prepare(preparation_workbench):
    make, api = preparation_workbench
    dialog = make()
    review_preparation(dialog, api)
    dialog.prepare_confirm.setChecked(True)
    assert dialog.prepare_button.isEnabled()
    dialog._step(1)
    dialog.root.setFocus()
    QTest.keyClick(dialog.root, Qt.Key.Key_End)
    QTest.keyClicks(dialog.root, "-changed")
    assert dialog._preview is None and not dialog._inspection_matches()
    assert not dialog.prepare_button.isEnabled()
    assert len([c for c in api.calls if c[0] == "POST" and c[1] == "remote_requests"]) == 1


def test_native_resume_reviews_original_attempt_and_exact_checkpoint(preparation_workbench):
    make, api = preparation_workbench
    dialog = make()
    review_preparation(dialog, api)
    dialog.prepare_confirm.setChecked(True)
    QTest.mouseClick(dialog.prepare_button, Qt.MouseButton.LeftButton)
    until(
        lambda: (
            dialog._progress
            and dialog._progress["review"]["action"] == "prepare"
            and not dialog._busy
        )
    )
    original = dialog._source
    receipt = prepared_receipt(original, phase="installing")
    api.records[original["requestId"]] = progress(original, "needs_reconciliation", receipt)
    QTest.mouseClick(dialog.refresh_request, Qt.MouseButton.LeftButton)
    until(lambda: dialog._progress["state"] == "needs_reconciliation" and not dialog._busy)
    capture(dialog, "native-remote-prepare-recovery")
    QTest.mouseClick(dialog.resume_request, Qt.MouseButton.LeftButton)
    until(lambda: dialog._remote_review["action"] == "resume" and not dialog._busy)
    assert dialog._remote_review["sourceRequestId"] == original["requestId"]
    assert dialog._remote_review["checkpointSha256"] == receipt["checkpointSha256"]
    assert dialog._source == original
