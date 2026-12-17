"""Native source browsing must reuse the existing scoped research receipts."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest

from potbot.desktop_checked_research import (
    ROLES,
    CheckedResearchClient,
    ReviewedResearchPlan,
    create_checked_research_widget,
)
from potbot.desktop_settings_client import NativeConnection, NativeSettingsError
from potbot.domain.research_evidence import build_citation
from potbot.research.contracts import ResearchAction, ResearchQuery, ResearchScope
from potbot.research.desktop_sources import selection_byte_range
from tests.unit.test_ui_research import query_body

WORKSPACE, OWNER, EPISODE, RUN, REPOSITORY = (str(UUID(int=i)) for i in range(1, 6))
TEXT = "Alpha 🛰 café\nThe result is checked."
URL = "https://example.org/research/sources"
BASE = "/v1/ui/research"
DATE = "2026-12-12T09:00:00+00:00"


class HomeSources:
    def __init__(self):
        self.scope = {"workspaceId": WORKSPACE, "principalId": OWNER}
        self.action = ResearchAction(
            UUID(int=8),
            ResearchScope(
                UUID(WORKSPACE),
                UUID(EPISODE),
                UUID(int=10),
                UUID(int=11),
                UUID(int=12),
                UUID(REPOSITORY),
                "1" * 64,
            ),
            ResearchQuery.from_dict(query_body()),
        )
        self.run = {
            "id": RUN,
            "episodeId": EPISODE,
            "state": "succeeded",
            "actionId": str(self.action.action_id),
            "createdAt": DATE,
            "recordIntegrityValid": True,
            "receiptSha256": "2" * 64,
        }
        self.execution = {"scope": self.scope, "run": self.run, "action": self.action.to_dict()}
        self.document = {
            "runId": RUN,
            "sourceId": "3" * 64,
            "id": "3" * 64,
            "requestedUrl": URL,
            "resolvedUrl": URL,
            "rawSha256": "4" * 64,
            "extractionSha256": "5" * 64,
            "extractionArtifactId": str(UUID(int=9)),
            "status": "extracted",
            "retrievedAt": DATE,
        }
        self.extraction = {
            "schema": "potbot-extracted-source/v1",
            "status": "extracted",
            "complete": True,
            "sourceSha256": self.document["rawSha256"],
            "text": TEXT,
            "textSha256": sha256(TEXT.encode()).hexdigest(),
            "license": "unknown",
            "metadata": {"title": "Fixture", "publishedAt": None, "publicationProvenance": None},
            "segments": [
                {
                    "startByte": 0,
                    "endByte": len(TEXT.encode()),
                    "kind": "text",
                    "locator": "literal",
                    "page": None,
                },
            ],
        }
        self.posted = []
        self.invalid_quote = False
        self.client = CheckedResearchClient(
            NativeConnection(
                WORKSPACE, "Workspace", "http://127.0.0.1:8765", "a" * 40, principal_id=OWNER
            ),
            self.transport,
        )

    def transport(self, method, url, headers, body):
        target = urlsplit(url)
        path = target.path
        assert target.netloc == "127.0.0.1:8765"
        assert headers["X-Potbot-Workspace"] == WORKSPACE
        assert headers["X-Potbot-Expected-Principal"] == OWNER
        assert "X-Potbot-Setup-Token" not in headers
        result = {"schema": "potbot-research-workbench/v1", "scope": self.scope}
        if path == BASE + "/runs":
            assert method == "GET" and f"episodeId={EPISODE}" in target.query
            result.update(items=[self.execution], nextCursor=None)
        elif path == BASE + f"/runs/{RUN}/result":
            assert method == "GET" and body is None
            result.update(
                execution=self.execution,
                verification="verified",
                batch={"runId": RUN, "documents": [self.document]},
            )
        elif path == BASE + f"/runs/{RUN}/sources/{self.document['id']}":
            assert method == "GET" and body is None
            result.update(
                execution=self.execution, source=self.document, extraction=self.extraction
            )
        else:
            assert path == BASE + "/citations" and method == "POST"
            assert headers["Origin"] == "http://127.0.0.1:3100"
            assert body is not None
            spec = json.loads(body)
            self.posted.append(spec)
            citation = build_citation(
                spec,
                self.document,
                self.extraction,
                research_scope=self.action.scope,
                receipt_sha256=self.run["receiptSha256"],
                freshness_seconds=0,
            )
            result["citation"] = citation | ({"quote": "unrelated"} if self.invalid_quote else {})
        return 200, json.dumps(result, ensure_ascii=False).encode("utf-8")


def read_source(home):
    browser = home.client.sources(EPISODE)
    (run,) = browser.runs().runs
    (document,) = browser.documents(run)
    return browser, browser.source(run, document)


def test_verified_quote_is_scoped_to_the_task_and_original_source_bytes():
    home = HomeSources()
    browser, source = read_source(home)
    assert selection_byte_range(TEXT, TEXT, 6, 8) == (6, 10)
    selection, quote = browser.verify(source, 6, 10, None)
    assert quote == "🛰"
    assert selection == {
        "repository_state_id": REPOSITORY,
        "allow_hosted_disclosure": False,
        "citations": home.posted,
    }
    with pytest.raises(ValueError):
        selection_byte_range(TEXT, TEXT.replace("é", "e"), 6, 8)
    with pytest.raises(ValueError):
        browser.verify(source, 7, 10, None)
    with pytest.raises(NativeSettingsError) as error:
        browser.verify(source, 0, 5, selection | {"repository_state_id": str(UUID(int=42))})
    assert error.value.code == "snapshot" and len(home.posted) == 1


@pytest.mark.parametrize("mismatch", ["episode", "principal", "text", "reply"])
def test_source_browsing_rejects_changed_authority_or_evidence(mismatch):
    home = HomeSources()
    if mismatch == "episode":
        home.run["episodeId"] = str(UUID(int=45))
    elif mismatch == "principal":
        home.scope["principalId"] = str(UUID(int=45))
    elif mismatch == "text":
        home.extraction["text"] += " Changed bytes."
    else:
        home.invalid_quote = True
    with pytest.raises(NativeSettingsError):
        browser, source = read_source(home)
        browser.verify(source, 6, 10, None)
    assert len(home.posted) == int(mismatch == "reply")


def test_bounded_research_response_accepts_original_locations_above_settings_limit():
    home = HomeSources()
    home.extraction["segments"] += [
        {"startByte": 0, "endByte": 1, "kind": "text", "locator": "L" * 1900, "page": None}
        for _ in range(300)
    ]
    assert len(json.dumps(home.extraction).encode()) > 524288
    browser, source = read_source(home)
    assert browser.verify(source, 6, 10, None)[1] == "🛰"


def test_qt_selects_a_retained_quote_and_updates_only_the_review_draft(monkeypatch, request):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPlainTextEdit, QPushButton

    from tests.native_qt_cleanup import dispose_qt_widgets

    application = QApplication.instance() or QApplication([])
    home = HomeSources()
    widget = create_checked_research_widget(client_loader=lambda: home.client)
    request.addfinalizer(lambda: dispose_qt_widgets([widget]))
    plan = {
        "task": "Compare a known retained fact.",
        "constraints": [],
        "evidence": [],
        "stages": [
            {"policy_id": str(UUID(int=i + 25)), "role": role, "request": {"episode_id": EPISODE}}
            for i, role in enumerate(ROLES)
        ],
    }
    widget.plan = ReviewedResearchPlan("plan.json", json.dumps(plan).encode())
    widget._controls()
    failures = []

    def wait_until(condition):
        for _ in range(100):
            if condition():
                return
            QTest.qWait(20)
        raise AssertionError("The retained source browser did not update")

    def exercise():
        dialog = widget.findChild(QDialog, "checkedResearchSourceBrowser")
        try:
            assert dialog is not None
            runs = dialog.findChild(QComboBox, "retainedResearchRuns")
            wait_until(lambda: runs.count() == 1 and runs.isEnabled())
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            buttons["Load documents"].click()
            wait_until(buttons["Read source"].isEnabled)
            buttons["Read source"].click()
            text = dialog.findChild(QPlainTextEdit, "retainedResearchText")
            wait_until(lambda: text.isEnabled() and text.toPlainText() == TEXT)
            cursor = text.textCursor()
            cursor.setPosition(6)
            cursor.setPosition(8, QTextCursor.MoveMode.KeepAnchor)
            text.setTextCursor(cursor)
            assert buttons["Verify quote"].isEnabled()
            buttons["Verify quote"].click()
            wait_until(buttons["Add citation to draft"].isEnabled)
            capture = os.environ.get("POTBOT_QT_SOURCE_CAPTURE")
            if capture:
                assert not Path(capture).exists() and dialog.grab().save(capture, "PNG")
            buttons["Add citation to draft"].click()
        except Exception as error:
            failures.append(error)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, exercise)
    widget.source_browser.click()
    assert not failures, failures
    assert json.loads(widget.plan.raw) == plan | {
        "evidence_citations": {
            "repository_state_id": REPOSITORY,
            "allow_hosted_disclosure": False,
            "citations": home.posted,
        }
    }
    assert len(home.posted) == 1
    application.processEvents()
