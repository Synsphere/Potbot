"""Check native research against the Home wire contract and its Qt controls."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import replace
from typing import Any

import pytest

from potbot.desktop_checked_research import (
    ROLES,
    CheckedResearchClient,
    create_checked_research_widget,
    load_research_plan,
)
from potbot.desktop_settings_client import NativeConnection, NativeSettingsError
from potbot.domain.serialization import content_hash

WORKSPACE = "12345678-1234-4123-8123-1234567890ab"
PRINCIPAL = "23456789-2345-4234-8234-234567890abc"
RUN = "34567890-3456-4345-8345-34567890abcd"
DECISION = "4567890a-4567-4456-8456-4567890abcde"
FALLBACK = "567890ab-5678-4567-8567-567890abcdef"
BASE = "http://127.0.0.1:8765"
TOKEN = "fixture-native-access-" * 3
SETUP = "fixture-operator-setup-" * 3
ANSWER = '{"counts":{"fixture":1}}'


class FixtureHome:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.failed = False
        self.state = "completed"
        self.stage = 0
        self.lose_advance = False
        self.reject_start = False
        self.commands: list[tuple[str, bytes]] = []
        self.result_text = ANSWER

    def connect(self, *, setup: bool = True) -> CheckedResearchClient:
        return CheckedResearchClient(
            NativeConnection(
                WORKSPACE,
                "Local workspace",
                BASE,
                TOKEN,
                principal_id=PRINCIPAL,
                setup=lambda: SETUP if setup else None,
            ),
            self.transport,
        )

    def transport(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        assert url.startswith(BASE)
        assert headers["Authorization"] == "Bearer " + TOKEN
        assert headers["X-Potbot-Workspace"] == WORKSPACE
        assert headers["X-Potbot-Expected-Principal"] == PRINCIPAL
        path = url.removeprefix(BASE)
        self.paths.append(path)
        if method == "POST":
            assert body is not None and headers["Content-Type"] == "application/json"
            assert headers["Origin"] == "http://127.0.0.1:3100"
            self.commands.append((path, body))
            command = json.loads(body)
            if path.endswith("/start"):
                assert "X-Potbot-Setup-Token" not in headers and set(command) == {"confirm", "plan"}
                assert command["confirm"] is True
                if self.reject_start:
                    return 400, b"a private backend error"
                self.state, self.stage = "active", 0
            else:
                assert path.endswith("/advance") and headers["X-Potbot-Setup-Token"] == SETUP
                assert command == {"confirm": True, "expected_stage": self.stage}
                self.stage += 1
                if self.lose_advance:
                    self.lose_advance = False
                    return 503, b""
        else:
            assert method == "GET" and body is None and "X-Potbot-Setup-Token" not in headers
        receipt = {"decision_id": DECISION, "output_sha256": content_hash(ANSWER)}
        if self.failed:
            return 403, b"a private backend error"
        if path.endswith("/result"):
            row = receipt | {
                "schema": "potbot.checked-reasoning-result/1",
                "role": "synthesizer",
                "role_contract_valid": True,
                "text": self.result_text,
                "semantic_correctness": "verified_against_frozen_records",
            }
        else:
            active = self.state == "active"
            row = {
                "run_id": RUN,
                "state": self.state,
                "stage_index": self.stage if active else 3,
                "phase": ROLES[self.stage] if active else None,
                "error_code": None,
                "completed": [receipt] * (self.stage if active else 3),
                "step_history": [{"step": role, "model": "qwen2.5-coder:1.5b"} for role in ROLES],
                "model_choices": {
                    "synthesizer": {
                        "selected_policy_id": DECISION,
                        "candidates": [
                            {"policy_id": FALLBACK, "model": "qwen3.5:0.8b", "status": "held"},
                            {
                                "policy_id": DECISION,
                                "model": "qwen2.5-coder:1.5b",
                                "status": "available",
                            },
                        ],
                        "learning": {"reason": "declared_order"},
                    }
                },
            }
            if active:
                row["token_limit"] = "retry_in_progress"
        return 200, json.dumps(row).encode()


def test_native_reads_the_owned_run_and_matches_the_final_receipt() -> None:
    service = FixtureHome()
    observed = service.connect().read(RUN)
    path = f"/v1/ui/checked-reasoning/{RUN}"
    assert service.paths == [path, path + "/result"]
    assert observed.state == "completed" and observed.answer == ANSWER
    assert observed.stages[2].model == "qwen2.5-coder:1.5b"
    assert observed.stages[2].candidates == (("qwen3.5:0.8b", "held"),)
    assert observed.stages[2].receipt == (DECISION, content_hash(ANSWER))
    assert observed.workbench_url.endswith(f"workspace={WORKSPACE}&run={RUN}")


@pytest.mark.parametrize(
    ("defect", "code"), [("scope", "scope"), ("changed result", "invalid_response")]
)
def test_native_rejects_unowned_or_mismatched_research(defect: str, code: str) -> None:
    service = FixtureHome()
    service.failed = defect == "scope"
    service.result_text = '{"counts":{"fixture":9}}'
    with pytest.raises(NativeSettingsError) as error:
        service.connect().read(RUN)
    assert error.value.code == code
    assert "private backend error" not in str(error.value)


def test_native_rejects_a_run_id_before_calling_home() -> None:
    service = FixtureHome()
    with pytest.raises(NativeSettingsError) as error:
        service.connect().read("../result")
    assert error.value.code == "run_id"
    assert not service.paths


def test_qt_refreshes_a_compact_retry_then_displays_its_checked_result() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") != "1":
        pytest.importorskip("PySide6", reason="Qt desktop runtime has its own CI lane")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    service = FixtureHome()
    service.state = "active"
    entered = threading.Event()
    release = threading.Event()

    def read(run_id: str) -> Any:
        entered.set()
        assert release.wait(4)
        return service.connect().read(run_id)

    widget = create_checked_research_widget(read=read)
    widget.show()
    try:
        widget.run_id.setText(RUN)
        QTest.mouseClick(widget.inspect, Qt.MouseButton.LeftButton)
        assert entered.wait(2)
        assert widget.notice.text() == "Reading Home research…"
        assert not widget.inspect.isEnabled()
        release.set()
        for _ in range(60):
            if widget.inspect.isEnabled():
                break
            QTest.qWait(25)
        assert widget.stages.topLevelItem(0).text(1) == "Active"
        assert "shorter prompt under the same limits" in widget.notice.text()
        assert widget.answer.isHidden() and len(service.paths) == 1

        service.state = "completed"
        QTest.mouseClick(widget.inspect, Qt.MouseButton.LeftButton)
        for _ in range(60):
            if widget.inspect.isEnabled():
                break
            QTest.qWait(25)
        assert widget.notice.text() == "Completed"
        assert widget.stages.topLevelItem(2).text(2) == "qwen2.5-coder:1.5b"
        assert widget.answer.toPlainText() == ANSWER
        assert widget.answer_label.text() == "Verified against frozen records"
        assert widget.open_web.isEnabled()
        widget.run_id.clear()
        assert widget.answer.isHidden() and not widget.open_web.isEnabled()
    finally:
        release.set()
        dispose_qt_widgets([widget])
        assert application is not None


def reviewed_fixture() -> bytes:
    return (
        json.dumps(
            {
                "task": "Count the fixture records",
                "constraints": [],
                "evidence": [],
                "stages": [
                    {"role": role, "policy_id": policy, "request": {"episode_id": RUN}}
                    for role, policy in zip(ROLES, (DECISION, FALLBACK, WORKSPACE), strict=True)
                ],
            },
            indent=2,
        ).encode()
        + b"\n"
    )


def test_native_start_preserves_the_reviewed_file_and_advance_uses_its_checkpoint(tmp_path) -> None:
    service = FixtureHome()
    path = tmp_path / "reviewed.json"
    raw = reviewed_fixture()
    path.write_bytes(raw)
    selected = load_research_plan(path)
    path.write_bytes(b"changed after review")
    client = service.connect()
    started = client.start(RUN, selected)
    assert started.state == "active" and started.stage_index == 0
    assert service.commands == [
        (f"/v1/ui/checked-reasoning/{RUN}/start", b'{"confirm":true,"plan":' + raw + b"}")
    ]
    changed = client.advance(started)
    assert changed.stage_index == 1
    assert json.loads(service.commands[-1][1]) == {"confirm": True, "expected_stage": 0}


def test_native_advance_requires_the_inspected_owner_and_setup_before_post() -> None:
    service = FixtureHome()
    service.state = "active"
    client = service.connect()
    run = client.read(RUN)
    with pytest.raises(NativeSettingsError, match="authorization"):
        client.advance(replace(run, principal_id=FALLBACK))
    with pytest.raises(NativeSettingsError) as error:
        service.connect(setup=False).advance(run)
    assert error.value.code == "setup"
    with pytest.raises(NativeSettingsError) as error:
        client.advance(replace(run, token_limit="retry_exhausted"))
    assert error.value.code == "conflict"
    assert not service.commands


@pytest.mark.parametrize(
    "content",
    [
        b'{"task":"different","task":"duplicate","constraints":[],"evidence":[],"stages":[]}',
        b" " * 32769,
        reviewed_fixture().replace(b"hypothesis_generator", b"synthesizer", 1),
        reviewed_fixture().replace(b'"evidence": []', b'"evidence": [], "workflow_step": {}', 1),
    ],
    ids=["duplicate-fields", "oversized", "wrong-role", "workflow-step"],
)
def test_native_rejects_an_invalid_reviewed_plan_before_sending_it(tmp_path, content) -> None:
    file = tmp_path / "invalid.json"
    file.write_bytes(content)
    with pytest.raises(NativeSettingsError) as error:
        load_research_plan(file)
    assert error.value.code == "plan"


def test_qt_reviews_the_plan_and_requires_readback_after_a_lost_advance(
    tmp_path, monkeypatch
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") != "1":
        pytest.importorskip("PySide6", reason="Qt desktop runtime has its own CI lane")
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QMessageBox,
        QPlainTextEdit,
    )

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    service = FixtureHome()
    source = tmp_path / "checked-plan.json"
    source.write_bytes(reviewed_fixture())
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    widget = create_checked_research_widget(client_loader=service.connect)
    widget.show()
    reviewed = []

    def confirm():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        plan = dialog.findChild(QPlainTextEdit)
        reviewed.append(json.loads(plan.toPlainText()))
        buttons = dialog.findChild(QDialogButtonBox)
        QTest.mouseClick(
            buttons.button(QDialogButtonBox.StandardButton.Ok), Qt.MouseButton.LeftButton
        )

    def close_late_dialog():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.reject()

    timeout = QTimer(widget)
    timeout.setSingleShot(True)
    timeout.timeout.connect(close_late_dialog)

    def click(button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        for _ in range(80):
            if widget.inspect.isEnabled():
                return
            QTest.qWait(25)
        pytest.fail("Native research operation did not settle")

    try:
        QTest.mouseClick(widget.new_id, Qt.MouseButton.LeftButton)
        assert len(widget.run_id.text()) == 36
        widget.run_id.setText(RUN)
        assert not widget.start_button.isEnabled() and not widget.advance_button.isEnabled()
        click(widget.load_plan)
        assert widget.start_button.isEnabled()
        service.reject_start = True
        timeout.start(1000)
        QTimer.singleShot(25, confirm)
        click(widget.start_button)
        assert "Home rejected" in widget.notice.text()
        assert widget.start_button.isEnabled()
        service.reject_start = False
        timeout.start(1000)
        QTimer.singleShot(25, confirm)
        click(widget.start_button)
        timeout.stop()
        assert reviewed == [json.loads(reviewed_fixture())] * 2
        assert widget.advance_button.isEnabled() and widget.run.stage_index == 0

        service.lose_advance = True
        click(widget.advance_button)
        assert "Command outcome unconfirmed" in widget.notice.text()
        assert not widget.advance_button.isEnabled() and not widget.start_button.isEnabled()
        assert len(service.commands) == 3

        click(widget.inspect)
        assert widget.run.stage_index == 1 and widget.advance_button.isEnabled()
        assert len(service.commands) == 3
    finally:
        timeout.stop()
        dispose_qt_widgets([widget])
        assert application is not None
