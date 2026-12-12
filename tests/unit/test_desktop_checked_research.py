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
    plan_with_citations,
)
from potbot.desktop_settings_client import NativeConnection, NativeSettingsError
from potbot.domain.serialization import content_hash

WORKSPACE = "12345678-1234-4123-8123-1234567890ab"
PRINCIPAL = "23456789-2345-4234-8234-234567890abc"
RUN = "34567890-3456-4345-8345-34567890abcd"
DECISION = "4567890a-4567-4456-8456-4567890abcde"
FALLBACK = "567890ab-5678-4567-8567-567890abcdef"
CHECK_JOB = "67890abc-6789-4678-8678-67890abcdef0"
MODEL_JOB = "7890abcd-7890-4789-8789-7890abcdef01"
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
        self.lose_interrupt = False
        self.ignore_interrupt = False
        self.reject_start = False
        self.allocated = True
        self.guidance: list[str] = []
        self.lose_guide = False
        self.commands: list[tuple[str, bytes]] = []
        self.result_text = ANSWER
        self.status_updates: dict[str, Any] = {}
        self.history_page = {
            "workspace_id": WORKSPACE,
            "principal_id": PRINCIPAL,
            "items": [
                {
                    "run_id": RUN,
                    "state": "completed",
                    "stage_index": 3,
                    "created_at": "2026-12-12T03:00:00.000000+00:00",
                }
            ],
            "next_before": None,
        }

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
            elif path.endswith("/interrupt"):
                assert "X-Potbot-Setup-Token" not in headers
                assert command == {"confirm": True}
                if not self.ignore_interrupt:
                    self.state = "interrupted"
                if self.lose_interrupt:
                    return 503, b""
            elif path.endswith("/guide"):
                assert "X-Potbot-Setup-Token" not in headers
                assert command["confirm"] is True and command["expected_stage"] == self.stage
                self.guidance = command["constraints"]
                if self.lose_guide:
                    return 503, b""
            else:
                assert path.endswith("/advance") and headers["X-Potbot-Setup-Token"] == SETUP
                assert command == {"confirm": True, "expected_stage": self.stage}
                self.stage += 1
                self.guidance = []
                if self.lose_advance:
                    self.lose_advance = False
                    return 503, b""
        else:
            assert method == "GET" and body is None and "X-Potbot-Setup-Token" not in headers
            if path.partition("?")[0].endswith("/history"):
                return 200, json.dumps(self.history_page).encode()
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
            index = 3 if self.state == "completed" else self.stage
            row = {
                "run_id": RUN,
                "state": self.state,
                "stage_index": index,
                "phase": ROLES[index] if index < len(ROLES) else None,
                "decision_id": DECISION if self.allocated and index < len(ROLES) else None,
                "check_job_id": CHECK_JOB if self.allocated and index < len(ROLES) else None,
                "job_id": MODEL_JOB if self.allocated and index < len(ROLES) else None,
                "error_code": None,
                "completed": [receipt] * index,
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
            if active and self.allocated:
                row["token_limit"] = "retry_in_progress"
            if self.guidance:
                row["operator_constraints"] = self.guidance
            row.update(self.status_updates)
        return 200, json.dumps(row).encode()


def test_native_reads_the_owned_run_and_matches_the_final_receipt() -> None:
    service = FixtureHome()
    observed = service.connect().read(RUN)
    path = f"/v1/ui/checked-reasoning/{RUN}"
    assert service.paths == [path, path + "/result"]
    assert observed.state == "completed" and observed.answer == ANSWER
    assert observed.stages[2].model == "qwen2.5-coder:1.5b"
    assert observed.stages[2].preferred == ("qwen3.5:0.8b", "held")
    assert observed.stages[2].candidates == (("qwen3.5:0.8b", "held"),)
    assert observed.stages[2].receipt == (DECISION, content_hash(ANSWER))
    assert observed.stages[2].model_history[0].performance is None
    assert observed.workbench_url.endswith(f"workspace={WORKSPACE}&run={RUN}")


def measured_history_fixture() -> dict[str, Any]:
    counts = {
        "attempts": 3,
        "tasks": 2,
        "adopted": 3,
        "completed_workflows": 2,
        "fact_passes": 2,
        "fact_failures": 0,
        "reviewed_acceptable": 1,
        "reviewed_regression": 0,
        "reviewed_inconclusive": 1,
    }
    alternative = counts | {"policy_id": FALLBACK, "attempts": 2, "adopted": 2}
    return {
        "step_history": [{"step": role, "model": "qwen2.5-coder:1.5b"} for role in ROLES[:2]]
        + [
            counts
            | {
                "step": "synthesizer",
                "model": "qwen2.5-coder:1.5b",
                "policy_id": DECISION,
                "review_current": True,
                "verification_focus": None,
                "alternatives": [alternative],
            }
        ],
        "model_choices": {
            "synthesizer": {
                "selected_policy_id": DECISION,
                "candidates": [
                    {"policy_id": WORKSPACE, "model": "held-model", "status": "held"},
                    {
                        "policy_id": FALLBACK,
                        "model": "qwen3.5:0.8b",
                        "status": "available",
                        "context_profile": "checked_facts_only_v1",
                    },
                    {
                        "policy_id": DECISION,
                        "model": "qwen2.5-coder:1.5b",
                        "status": "available",
                        "context_profile": "checked_facts_prepared_v1",
                    },
                ],
                "learning": {
                    "reason": "lower_reported_tokens",
                    "sample_window": 32,
                    "tasks": {
                        FALLBACK: {"passed": 2, "failed": 0},
                        DECISION: {"passed": 2, "failed": 0},
                    },
                    "usage_comparison": {
                        "metric": "provider_tokens",
                        "matched_inputs": 2,
                        "first_total": 220,
                        "selected_total": 175,
                    },
                    "scope": {"internal": "do-not-display"},
                },
            }
        },
    }


def test_native_model_history_joins_measurements_by_policy_not_display_name() -> None:
    service = FixtureHome()
    service.status_updates = measured_history_fixture()
    candidates = service.status_updates["model_choices"]["synthesizer"]["candidates"]
    candidates[0]["model"] = candidates[1]["model"] = candidates[2]["model"]
    stage = service.connect().read(RUN).stages[2]
    held, baseline, selected = stage.model_history
    assert held.status == "held" and held.performance is None and held.graded_tasks is None
    assert baseline.performance is not None and baseline.performance.attempts == 2
    assert selected.status == "selected" and selected.graded_tasks == (2, 0)
    assert selected.performance is not None and selected.performance.completed_workflows == 2
    assert stage.comparison is not None and stage.comparison.selected_total == 175
    assert "do-not-display" not in repr(stage)
    assert not service.commands


@pytest.mark.parametrize(
    "defect", ("overflow", "boolean", "invalid_total", "foreign_policy", "unmatched_usage")
)
def test_native_rejects_invalid_model_history(defect: str) -> None:
    service = FixtureHome()
    service.status_updates = measured_history_fixture()
    history = service.status_updates["step_history"][2]
    if defect == "overflow":
        history["attempts"] = 33
    elif defect == "boolean":
        history["attempts"] = True
    elif defect == "invalid_total":
        history["completed_workflows"] = 4
    elif defect == "foreign_policy":
        history["alternatives"][0]["policy_id"] = RUN
    else:
        service.status_updates["model_choices"]["synthesizer"]["learning"]["usage_comparison"][
            "matched_inputs"
        ] = 3
    with pytest.raises(NativeSettingsError) as error:
        service.connect().read(RUN)
    assert error.value.code == "invalid_response"
    assert service.paths == [f"/v1/ui/checked-reasoning/{RUN}"] and not service.commands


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


def test_native_history_checks_scope_cursor_and_metadata_before_display() -> None:
    service = FixtureHome()
    client = service.connect(setup=False)
    assert client.history(CHECK_JOB).items[0].run_id == RUN
    assert service.paths == [f"/v1/ui/checked-reasoning/history?before={CHECK_JOB}"]
    with pytest.raises(NativeSettingsError):
        client.history("?limit=100")
    assert len(service.paths) == 1
    service.history_page["principal_id"] = FALLBACK
    with pytest.raises(NativeSettingsError) as error:
        client.history()
    assert error.value.code == "scope"
    service.history_page["principal_id"] = PRINCIPAL
    service.history_page["next_before"] = RUN
    with pytest.raises(NativeSettingsError) as error:
        client.history()
    assert error.value.code == "invalid_response"
    assert not service.commands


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
        service.status_updates = measured_history_fixture()
        QTest.mouseClick(widget.inspect, Qt.MouseButton.LeftButton)
        for _ in range(60):
            if widget.inspect.isEnabled():
                break
            QTest.qWait(25)
        assert widget.notice.text() == "Completed"
        assert widget.stages.topLevelItem(2).text(2) == "qwen2.5-coder:1.5b"
        stage = widget.stages.topLevelItem(2)
        model_history = next(
            stage.child(i)
            for i in range(stage.childCount())
            if stage.child(i).text(0) == "Model history at plan start"
        )
        assert model_history.child(0).text(1) == "Held"
        assert model_history.child(0).child(0).text(1) == "Not recorded"
        assert model_history.child(2).text(1) == "Selected"
        assert model_history.child(2).child(0).text(2) == "Prepared facts"
        assert (
            model_history.child(3).text(2)
            == "2 matched inputs · 220 → 175 provider-reported tokens"
        )
        assert widget.answer.toPlainText() == ANSWER
        assert widget.answer_label.text() == "Verified against frozen records"
        assert widget.open_web.isEnabled()
        widget.run_id.clear()
        assert widget.answer.isHidden() and not widget.open_web.isEnabled()
        assert widget.stages.topLevelItemCount() == 0 and not service.commands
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


def citation_fixture() -> dict[str, Any]:
    return {
        "repository_state_id": WORKSPACE,
        "allow_hosted_disclosure": False,
        "citations": [
            {
                "runId": RUN,
                "sourceId": "a" * 64,
                "quoteSha256": "b" * 64,
                "startByte": 5,
                "endByte": 25,
            }
        ],
    }


def test_native_citations_create_a_separate_exact_draft_without_sending(tmp_path):
    service = FixtureHome()
    path = tmp_path / "reviewed.json"
    path.write_bytes(reviewed_fixture())
    original = load_research_plan(path)
    selection = citation_fixture()
    edited = plan_with_citations(original, json.dumps(selection))
    assert path.read_bytes() == original.raw
    assert json.loads(edited.raw) == json.loads(original.raw) | {"evidence_citations": selection}
    assert not service.commands
    for invalid in (
        selection | {"allow_hosted_disclosure": "no"},
        selection | {"citations": selection["citations"] * 2},
        selection | {"citations": [selection["citations"][0] | {"endByte": 2000}]},
    ):
        with pytest.raises(NativeSettingsError) as error:
            plan_with_citations(original, json.dumps(invalid))
        assert error.value.code == "citations"
    service.connect().start(RUN, edited)
    assert json.loads(service.commands[0][1])["plan"]["evidence_citations"] == selection


def test_native_guide_checks_stage_owner_and_exact_constraints_before_post():
    service = FixtureHome()
    service.state, service.stage, service.allocated = "active", 1, False
    client = service.connect(setup=False)
    run = client.read(RUN)
    for invalid in ((" too early",), ("same", "same"), ("é" * 129,)):
        with pytest.raises(NativeSettingsError) as error:
            client.guide(run, invalid)
        assert error.value.code == "guidance"
    for not_ready in (
        replace(run, stage_index=0),
        replace(run, decision_id=DECISION),
        replace(run, principal_id=FALLBACK),
    ):
        with pytest.raises(NativeSettingsError):
            client.guide(not_ready, ("Use the measured result",))
    assert not service.commands
    saved = client.guide(run, ("Use the measured result",))
    assert saved.guidance == ("Use the measured result",) and not saved.can_guide
    assert json.loads(service.commands[0][1]) == {
        "confirm": True,
        "expected_stage": 1,
        "constraints": ["Use the measured result"],
    }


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


def test_native_interrupt_only_sends_the_owned_active_run_confirmation() -> None:
    service = FixtureHome()
    service.state, service.stage = "active", 1
    client = service.connect(setup=False)
    run = client.read(RUN)
    for other in (replace(run, workspace_id=FALLBACK), replace(run, principal_id=FALLBACK)):
        with pytest.raises(NativeSettingsError) as error:
            client.interrupt(other)
        assert error.value.code == "scope"
    for state in ("completed", "interrupted", "blocked"):
        with pytest.raises(NativeSettingsError) as error:
            client.interrupt(replace(run, state=state))
        assert error.value.code == "conflict"
    assert not service.commands

    # Even an exhausted stage can be interrupted without an advancement token.
    stopped = client.interrupt(replace(run, token_limit="retry_exhausted"))
    path = f"/v1/ui/checked-reasoning/{RUN}/interrupt"
    assert service.commands == [(path, b'{"confirm":true}')]
    assert stopped.state == "interrupted" and stopped.stage_index == 1
    assert (stopped.decision_id, stopped.check_job_id, stopped.job_id) == (
        DECISION,
        CHECK_JOB,
        MODEL_JOB,
    )
    assert stopped.stages[0].receipt == run.stages[0].receipt
    assert not stopped.can_advance and not stopped.can_interrupt


def test_native_interrupt_does_not_accept_an_active_reply_as_confirmation() -> None:
    service = FixtureHome()
    service.state = "active"
    service.ignore_interrupt = True
    client = service.connect()
    with pytest.raises(NativeSettingsError) as error:
        client.interrupt(client.read(RUN))
    assert error.value.code == "invalid_response"
    assert len(service.commands) == 1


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


@pytest.mark.parametrize("lose_reply", [False, True], ids=["confirmed", "lost-reply"])
def test_qt_interrupts_only_after_confirmation_and_recovers_by_reading(
    monkeypatch, lose_reply: bool
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") != "1":
        pytest.importorskip("PySide6", reason="Qt desktop runtime has its own CI lane")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    service = FixtureHome()
    service.state, service.stage = "active", 1
    service.lose_interrupt = lose_reply
    widget = create_checked_research_widget(client_loader=service.connect)
    widget.show()
    confirmations = []

    def confirm(_widget, title, prompt, _buttons, default):
        assert title == "Interrupt run" and RUN in prompt and "reconciliation" in prompt
        assert default == QMessageBox.StandardButton.No
        confirmations.append(prompt)
        return (
            QMessageBox.StandardButton.No
            if len(confirmations) == 1
            else QMessageBox.StandardButton.Yes
        )

    def click(button):
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        for _ in range(80):
            if widget.inspect.isEnabled():
                return
            QTest.qWait(25)
        pytest.fail("Native research operation did not settle")

    monkeypatch.setattr(QMessageBox, "question", confirm)
    try:
        assert not widget.interrupt_button.isEnabled()
        widget.run_id.setText(RUN)
        click(widget.inspect)
        assert widget.interrupt_button.isEnabled()
        click(widget.interrupt_button)
        assert len(confirmations) == 1 and not service.commands
        click(widget.interrupt_button)
        assert len(confirmations) == 2 and len(service.commands) == 1
        assert not widget.interrupt_button.isEnabled() and not widget.advance_button.isEnabled()
        if lose_reply:
            assert "Command outcome unconfirmed" in widget.notice.text()
            assert widget.run.state == "active"
            click(widget.inspect)
            assert len(service.commands) == 1
        assert widget.run.state == "interrupted"
        assert "Linked jobs may still require reconciliation" in widget.notice.text()
        stage = widget.stages.topLevelItem(1)
        rows = {stage.child(i).text(0): stage.child(i).text(2) for i in range(stage.childCount())}
        assert rows == {"Decision": DECISION, "Check job": CHECK_JOB, "Model job": MODEL_JOB}
        assert not widget.interrupt_button.isEnabled() and not widget.advance_button.isEnabled()
        assert widget.open_web.isEnabled()
    finally:
        dispose_qt_widgets([widget])
        assert application is not None


def test_qt_loads_history_without_inspecting_until_a_run_is_explicitly_selected():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") != "1":
        pytest.importorskip("PySide6", reason="Qt desktop runtime has its own CI lane")
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    service = FixtureHome()
    widget = create_checked_research_widget(client_loader=service.connect)

    def wait():
        for _ in range(80):
            if widget.history_load.isEnabled():
                return
            QTest.qWait(25)
        pytest.fail("History read did not settle")

    try:
        widget.history_load.click()
        wait()
        assert service.paths == ["/v1/ui/checked-reasoning/history"]
        assert widget.run_id.text() == "" and widget.run is None
        assert widget.history_open.isEnabled() and not widget.history_older.isEnabled()
        widget.history_open.click()
        wait()
        assert widget.run_id.text() == RUN and widget.answer.toPlainText() == ANSWER
        path = f"/v1/ui/checked-reasoning/{RUN}"
        assert service.paths[1:] == [path, path + "/result"]
        assert not service.commands
    finally:
        dispose_qt_widgets([widget])
        assert application is not None


def test_qt_guidance_blocks_advance_and_recovers_a_lost_save_by_inspection(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") != "1":
        pytest.importorskip("PySide6", reason="Qt desktop runtime has its own CI lane")
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    service = FixtureHome()
    service.state, service.stage, service.allocated = "active", 1, False
    service.lose_guide = True
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    widget = create_checked_research_widget(client_loader=service.connect)
    widget.show()

    def click(button):
        button.click()
        for _ in range(80):
            if widget.inspect.isEnabled():
                return
            QTest.qWait(25)
        pytest.fail("Native research operation did not settle")

    try:
        widget.run_id.setText(RUN)
        click(widget.inspect)
        assert widget.advance_button.isEnabled()
        widget.guidance_editor.setPlainText("Use the measured result")
        assert not widget.advance_button.isEnabled() and widget.guide_button.isEnabled()
        click(widget.guide_button)
        assert "Command outcome unconfirmed" in widget.notice.text()
        assert not widget.advance_button.isEnabled() and not widget.guide_button.isEnabled()
        click(widget.inspect)
        assert widget.advance_button.isEnabled()
        assert widget.guidance_editor.isHidden() and not widget.guide_button.isEnabled()
        item = widget.stages.topLevelItem(1)
        assert any(
            item.child(i).text(2) == "Use the measured result" for i in range(item.childCount())
        )
        assert len(service.commands) == 1
    finally:
        dispose_qt_widgets([widget])
        assert application is not None
