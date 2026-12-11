"""Check native research against the Home wire contract and its Qt controls."""

from __future__ import annotations

import json
import os
import threading
from typing import Any

import pytest

from potbot.desktop_checked_research import (
    ROLES,
    CheckedResearchClient,
    create_checked_research_widget,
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
ANSWER = '{"counts":{"fixture":1}}'


class FixtureHome:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.failed = False
        self.state = "completed"
        self.result_text = ANSWER

    def connect(self) -> CheckedResearchClient:
        return CheckedResearchClient(
            NativeConnection(WORKSPACE, "Local workspace", BASE, TOKEN, principal_id=PRINCIPAL),
            self.transport,
        )

    def transport(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        assert method == "GET" and body is None and url.startswith(BASE)
        assert headers["Authorization"] == "Bearer " + TOKEN
        assert headers["X-Potbot-Workspace"] == WORKSPACE
        assert headers["X-Potbot-Expected-Principal"] == PRINCIPAL
        assert "X-Potbot-Setup-Token" not in headers
        path = url.removeprefix(BASE)
        self.paths.append(path)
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
                "stage_index": 0 if active else 3,
                "phase": "hypothesis_generator" if active else None,
                "error_code": None,
                "completed": [] if active else [receipt, receipt, receipt],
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
