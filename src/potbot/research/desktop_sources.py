"""Browse and verify the same retained research used by Home."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from queue import Empty, SimpleQueue
from typing import Any
from urllib.parse import urlencode

from potbot.controller.routed_reasoning_evidence import citation_selection
from potbot.desktop_settings_client import NativeSettingsError, _date, _hash, _object, _text, _uuid
from potbot.domain.errors import DomainError
from potbot.domain.research_evidence import build_citation
from potbot.domain.serialization import canonical_json
from potbot.research.contracts import ResearchAction

RESEARCH_PATH = "/v1/ui/research"
RESEARCH_RESPONSE_LIMIT = 1_500_000
SCHEMA = "potbot-research-workbench/v1"
Request = Callable[[str, bytes | None], dict[str, Any]]


@dataclass(frozen=True)
class RetainedRun:
    id: str
    created: str


@dataclass(frozen=True)
class RunPage:
    runs: tuple[RetainedRun, ...]
    after: str | None


@dataclass(frozen=True)
class RetainedDocument:
    id: str
    url: str
    raw_sha256: str
    extraction_sha256: str


@dataclass(frozen=True)
class ExtractedSource:
    run: RetainedRun
    source: dict[str, Any]
    extraction: dict[str, Any]
    action: ResearchAction
    receipt_sha256: str

    @property
    def text(self) -> str:
        return str(self.extraction["text"])


def selection_byte_range(text: str, shown: str, first: int, last: int) -> tuple[int, int]:
    """Convert Qt's UTF-16 positions to exact offsets in the retained UTF-8 bytes."""
    if text != shown or not 0 <= first < last:
        raise ValueError
    indexed = text.encode("utf-16-le")
    if last * 2 > len(indexed):
        raise ValueError
    start = len(indexed[: first * 2].decode("utf-16-le").encode("utf-8"))
    end = len(indexed[: last * 2].decode("utf-16-le").encode("utf-8"))
    return start, end


class RetainedResearchSources:
    def __init__(self, request: Request, workspace: str, principal: str, episode: str) -> None:
        self.request = request
        self.scope = {"workspaceId": _uuid(workspace), "principalId": _uuid(principal)}
        self.episode = _uuid(episode)

    def _read(self, path: str, body: bytes | None = None) -> dict[str, Any]:
        value = self.request(RESEARCH_PATH + path, body)
        if value.get("schema") != SCHEMA or value.get("scope") != self.scope:
            raise NativeSettingsError("scope")
        return value

    def runs(self, after: str | None = None) -> RunPage:
        query = {"episodeId": self.episode, "limit": "25"}
        if after is not None:
            query["after"] = after
        page = self._read("/runs?" + urlencode(query))
        entries = page["items"]
        cursor = page["nextCursor"]
        if (
            not isinstance(entries, list)
            or len(entries) > 25
            or (
                cursor is not None
                and (
                    not isinstance(cursor, str)
                    or not 1 <= len(cursor) <= 512
                    or cursor == after
                    or not entries
                    or any(not 33 <= ord(char) <= 126 for char in cursor)
                )
            )
        ):
            raise ValueError
        found: list[RetainedRun] = []
        seen: set[str] = set()
        for entry in entries:
            record = _object(entry)
            row = _object(record["run"])
            run_id = _uuid(row["id"])
            if record["scope"] != self.scope or row["episodeId"] != self.episode or run_id in seen:
                raise NativeSettingsError("scope")
            seen.add(run_id)
            if row["state"] == "succeeded" and row["recordIntegrityValid"] is True:
                found.append(RetainedRun(run_id, _date(row["createdAt"])))
        return RunPage(tuple(found), cursor)

    def _execution(self, value: dict[str, Any], run: RetainedRun) -> tuple[ResearchAction, str]:
        execution = _object(value["execution"])
        row = _object(execution["run"])
        action = ResearchAction.from_dict(execution["action"])
        if (
            execution["scope"] != self.scope
            or row["id"] != run.id
            or row["episodeId"] != self.episode
            or row["state"] != "succeeded"
            or row["recordIntegrityValid"] is not True
            or str(action.scope.workspace_id) != self.scope["workspaceId"]
            or str(action.scope.task_id) != self.episode
            or row["actionId"] != str(action.action_id)
        ):
            raise NativeSettingsError("scope")
        return action, _hash(row["receiptSha256"])

    def documents(self, run: RetainedRun) -> tuple[RetainedDocument, ...]:
        value = self._read(f"/runs/{_uuid(run.id)}/result")
        self._execution(value, run)
        if value["verification"] != "verified":
            raise NativeSettingsError("source_unverified")
        batch = _object(value["batch"])
        rows = batch["documents"]
        if batch["runId"] != run.id or not isinstance(rows, list) or len(rows) > 8:
            raise ValueError
        documents: list[RetainedDocument] = []
        seen: set[str] = set()
        for row in rows:
            record = _object(row)
            identity = _hash(record["sourceId"])
            if record["id"] != identity or record["runId"] != run.id or identity in seen:
                raise ValueError
            seen.add(identity)
            if record["status"] == "extracted":
                _uuid(record["extractionArtifactId"])
                documents.append(
                    RetainedDocument(
                        identity,
                        _text(record["resolvedUrl"], 2048),
                        _hash(record["rawSha256"]),
                        _hash(record["extractionSha256"]),
                    )
                )
        return tuple(documents)

    def source(self, run: RetainedRun, document: RetainedDocument) -> ExtractedSource:
        value = self._read(f"/runs/{_uuid(run.id)}/sources/{_hash(document.id)}")
        action, receipt = self._execution(value, run)
        source, extraction = _object(value["source"]), _object(value["extraction"])
        text = extraction["text"]
        if (
            source["runId"] != run.id
            or source["id"] != document.id
            or source["sourceId"] != document.id
            or source["resolvedUrl"] != document.url
            or source["rawSha256"] != document.raw_sha256
            or source["extractionSha256"] != document.extraction_sha256
            or extraction["schema"] != "potbot-extracted-source/v1"
            or extraction["status"] != "extracted"
            or extraction["complete"] is not True
            or extraction["sourceSha256"] != document.raw_sha256
            or not isinstance(text, str)
        ):
            raise NativeSettingsError("source_unverified")
        raw = text.encode("utf-8")
        if len(raw) > 262144 or sha256(raw).hexdigest() != _hash(extraction["textSha256"]):
            raise NativeSettingsError("source_unverified")
        return ExtractedSource(run, source, extraction, action, receipt)

    def verify(
        self, source: ExtractedSource, start: int, end: int, existing: dict[str, Any] | None
    ) -> tuple[dict[str, Any], str]:
        raw = source.text.encode("utf-8")
        if not 0 <= start < end <= len(raw):
            raise NativeSettingsError("quote_range")
        spec = {
            "runId": source.run.id,
            "sourceId": source.source["sourceId"],
            "startByte": start,
            "endByte": end,
            "quoteSha256": sha256(raw[start:end]).hexdigest(),
        }
        repository = str(source.action.scope.repository_state_id)
        selection = {
            "repository_state_id": repository,
            "allow_hosted_disclosure": False,
            "citations": [spec],
        }
        if existing is not None:
            prior = citation_selection(existing)
            if prior["repository_state_id"] != repository:
                raise NativeSettingsError("snapshot")
            selection = prior | {"citations": [*prior["citations"], spec]}
        selection = citation_selection(selection)
        expected = build_citation(
            spec,
            source.source,
            source.extraction,
            research_scope=source.action.scope,
            receipt_sha256=source.receipt_sha256,
            freshness_seconds=source.action.query.freshness_seconds,
        )
        reply = self._read("/citations", canonical_json(spec).encode("utf-8"))
        if reply.get("citation") != expected:
            raise NativeSettingsError("source_unverified")
        return selection, str(expected["quote"])


def browse_retained_citation(
    parent: Any,
    load: Callable[[], RetainedResearchSources],
    existing: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Keep source operations off the Qt event thread and edit only the local draft."""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFormLayout,
        QHBoxLayout,
        QLabel,
        QPlainTextEdit,
        QPushButton,
        QSpinBox,
        QVBoxLayout,
    )

    dialog = QDialog(parent)
    dialog.setWindowTitle("Browse retained research sources")
    dialog.setObjectName("checkedResearchSourceBrowser")
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)
    run_box, source_box = QComboBox(), QComboBox()
    run_box.setObjectName("retainedResearchRuns")
    source_box.setObjectName("retainedResearchDocuments")
    run_box.setAccessibleName("Completed research runs for this task")
    source_box.setAccessibleName("Retained documents")
    form.addRow("Research run", run_box)
    form.addRow("Document", source_box)
    actions = QHBoxLayout()
    older, load_docs, load_text = (
        QPushButton("Older runs"),
        QPushButton("Load documents"),
        QPushButton("Read source"),
    )
    for button in (older, load_docs, load_text):
        actions.addWidget(button)
    layout.addLayout(actions)

    page_text = QPlainTextEdit()
    page_text.setReadOnly(True)
    page_text.setAccessibleName("Retained source text")
    page_text.setObjectName("retainedResearchText")
    layout.addWidget(page_text)
    bounds = QFormLayout()
    low, high = QSpinBox(), QSpinBox()
    low.setAccessibleName("Start UTF-8 byte")
    high.setAccessibleName("End UTF-8 byte")
    bounds.addRow("Start byte", low)
    bounds.addRow("End byte (exclusive)", high)
    layout.addLayout(bounds)
    check = QPushButton("Verify quote")
    check.setObjectName("verifyRetainedResearchQuote")
    layout.addWidget(check)
    notice = QLabel()
    notice.setTextFormat(Qt.TextFormat.PlainText)
    notice.setWordWrap(True)
    layout.addWidget(notice)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    attach = buttons.button(QDialogButtonBox.StandardButton.Ok)
    attach.setText("Add citation to draft")
    layout.addWidget(buttons)

    page = RunPage((), None)
    documents: tuple[RetainedDocument, ...] = ()
    document: ExtractedSource | None = None
    verified: dict[str, Any] | None = None
    active: RetainedResearchSources | None = None
    messages: SimpleQueue[tuple[str, Any, str]] = SimpleQueue()
    timer = QTimer(dialog)
    timer.setInterval(45)
    errors = {
        "scope": "These retained sources are unavailable under the current workspace and task.",
        "source_unverified": "Home could not verify the retained source and its receipt.",
        "snapshot": "Use sources from the same repository snapshot as the draft's existing citations.",
        "quote_range": "Select an exact, nonempty quote of up to 1,024 UTF-8 bytes.",
    }

    def controls() -> None:
        busy = timer.isActive()
        run_box.setEnabled(not busy)
        source_box.setEnabled(not busy)
        page_text.setEnabled(not busy)
        low.setEnabled(not busy and document is not None)
        high.setEnabled(not busy and document is not None)
        older.setEnabled(not busy and page.after is not None)
        load_docs.setEnabled(not busy and run_box.currentIndex() >= 0)
        load_text.setEnabled(not busy and source_box.currentIndex() >= 0)
        check.setEnabled(
            not busy and document is not None and 0 < high.value() - low.value() <= 1024
        )
        attach.setEnabled(not busy and verified is not None)

    def begin(kind: str, caption: str, operation: Callable[[RetainedResearchSources], Any]) -> None:
        if timer.isActive():
            return
        notice.setText(caption)
        timer.start()
        controls()

        def work() -> None:
            nonlocal active
            try:
                if active is None:
                    active = load()
                messages.put((kind, operation(active), ""))
            except NativeSettingsError as error:
                messages.put((kind, None, error.code))
            except (DomainError, ValueError, TypeError, KeyError):
                messages.put(
                    (kind, None, "quote_range" if kind == "quote" else "source_unverified")
                )
            except Exception:
                messages.put((kind, None, "unavailable"))

        threading.Thread(target=work, daemon=True).start()

    def changed_range() -> None:
        nonlocal verified
        if verified is not None:
            notice.clear()
        verified = None
        controls()

    def changed_document() -> None:
        nonlocal document
        document = None
        page_text.clear()
        low.setRange(0, 0)
        high.setRange(0, 0)
        changed_range()

    def changed_run() -> None:
        nonlocal documents
        documents = ()
        source_box.clear()
        changed_document()

    def use_selection() -> None:
        if document is None or timer.isActive():
            return
        cursor = page_text.textCursor()
        if cursor.hasSelection():
            try:
                start, end = selection_byte_range(
                    document.text,
                    page_text.toPlainText(),
                    cursor.selectionStart(),
                    cursor.selectionEnd(),
                )
            except ValueError:
                return
            low.setValue(start)
            high.setValue(end)

    def poll() -> None:
        nonlocal page, documents, document, verified
        try:
            kind, data, error = messages.get_nowait()
        except Empty:
            return
        timer.stop()
        if error:
            notice.setText(errors.get(error, "Home could not read the retained research."))
        elif kind == "page":
            page = data
            run_box.clear()
            for run in page.runs:
                run_box.addItem(f"{run.created} · {run.id}")
            notice.setText(
                "Choose a completed research run."
                if page.runs
                else "This page has no completed retained research for the draft's task."
            )
        elif kind == "documents":
            documents = data
            for item in documents:
                source_box.addItem(item.url)
            notice.setText(
                "Choose a verified document to read."
                if documents
                else "This run has no retained extracted documents."
            )
        elif kind == "source":
            document = data
            limit = len(document.text.encode("utf-8"))
            low.setRange(0, limit)
            high.setRange(0, limit)
            page_text.setPlainText(document.text)
            notice.setText("Select text or set byte offsets, then verify the quote.")
        else:
            verified, quote = data
            notice.setText("Verified quote\n" + quote)
        controls()

    def read_page(after: str | None = None) -> None:
        begin("page", "Reading retained research…", lambda client: client.runs(after))

    def read_documents() -> None:
        run = page.runs[run_box.currentIndex()]
        changed_run()
        begin("documents", "Reading verified documents…", lambda client: client.documents(run))

    def read_source() -> None:
        run, item = page.runs[run_box.currentIndex()], documents[source_box.currentIndex()]
        changed_document()
        begin("source", "Reading retained source bytes…", lambda client: client.source(run, item))

    def verify_quote() -> None:
        snapshot = document
        if snapshot is not None and check.isEnabled():
            start, end = low.value(), high.value()
            changed_range()
            begin(
                "quote",
                "Verifying the exact quote…",
                lambda c: c.verify(snapshot, start, end, existing),
            )

    timer.timeout.connect(poll)
    run_box.currentIndexChanged.connect(changed_run)
    source_box.currentIndexChanged.connect(changed_document)
    page_text.selectionChanged.connect(use_selection)
    low.valueChanged.connect(changed_range)
    high.valueChanged.connect(changed_range)
    older.clicked.connect(lambda: read_page(page.after))
    load_docs.clicked.connect(read_documents)
    load_text.clicked.connect(read_source)
    check.clicked.connect(verify_quote)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    dialog.resize(730, 560)
    read_page()
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    timer.stop()
    dialog.deleteLater()
    return verified if accepted else None
