"""Exercise the native review path without scheduling any model calls."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from potbot.api.ui_checked_reasoning import register_checked_reasoning_routes
from potbot.controller.home_benchmark_review import benchmark_reviews
from potbot.desktop_benchmark_review import BenchmarkPage, benchmark_dialog
from potbot.desktop_checked_research import CheckedResearchClient, create_checked_research_widget
from potbot.desktop_settings_client import NativeConnection, NativeSettingsError
from potbot.domain.auth import WorkspaceContext
from potbot.domain.benchmark_review import BenchmarkReview
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import content_hash

ACTOR = WorkspaceContext(UUID(int=1), UUID(int=2))
PRINCIPAL = str(ACTOR.principal_id)
PIN = "a" * 64
PATH = "/v1/ui/checked-reasoning/benchmarks"


def record(status="held", index=0):
    request = {
        "anchor_run_id": str(UUID(int=110 + index)),
        "policy_id": str(UUID(int=45)),
        "policy_epoch": 3,
        "schedule_sha256": PIN,
        "decision_ids": [str(UUID(int=7))],
        "trigger": "independent_regression",
        "outcome_review_id": str(UUID(int=9)),
        "private": "hidden input",
    }
    if index:
        del request["trigger"], request["outcome_review_id"]
        request["decision_ids"].append(str(UUID(int=8)))
    receipt = {
        "status": status,
        "schedule_sha256": PIN,
        "advisory_only": True,
        "operator_review_required": True,
        "slot": index,
        "claims": 2,
        "reserved_paid_call_ceiling": 0,
        "reserved_cost_ceiling_microunits": 0,
        "path": "private/path",
    }
    if status in ("held", "completed"):
        receipt.update(
            run_id=str(uuid5(NAMESPACE_URL, f"potbot.benchmark-repeat/{PIN}/{index}")),
            report_sha256="c" * 64 if status == "completed" else None,
        )
    return {
        "id": UUID(int=20 + index),
        "recorded_at": datetime(2026, 12, 12 - index, 10, 30, tzinfo=UTC),
        "request": request,
        "job_key": "home-rebenchmark:" + content_hash([PRINCIPAL, request]),
        "job_state": "completed",
        "model": "example-small:0.8b",
        "receipt": receipt,
    }


class Store:
    def __init__(self, *rows):
        self.rows = rows

    @contextmanager
    def transaction(self, actor):
        assert actor == ACTOR
        yield self

    def execute(self, sql, params):
        assert sql.strip().startswith("SELECT") and "f.causation_id=q.id" in sql
        assert params == (ACTOR.principal_id, ACTOR.workspace_id, PRINCIPAL, 20)
        return SimpleNamespace(fetchall=lambda: self.rows)


def client(transport):
    return CheckedResearchClient(
        NativeConnection(
            str(ACTOR.workspace_id),
            "Fixture",
            "http://127.0.0.1:8765",
            "fixture-native-access-" * 3,
            principal_id=PRINCIPAL,
        ),
        transport,
    )


def test_home_to_native():
    app = FastAPI()
    register_checked_reasoning_routes(
        app,
        Store(record(), record("completed", 1), record("missed", 2)),
        lambda token: ACTOR,
        (),
        ACTOR.workspace_id,
        lambda token: pytest.fail("No setup needed"),
    )
    with TestClient(app) as http:

        def transport(method, url, headers, body):
            assert method == "GET" and url.endswith(PATH) and body is None
            assert "X-Potbot-Setup-Token" not in headers
            response = http.get(PATH, headers=headers)
            assert "no-store" in response.headers["cache-control"]
            assert "hidden input" not in response.text and "private/path" not in response.text
            return response.status_code, response.content

        items = client(transport).benchmarks().items
        assert [item.status for item in items] == ["held", "completed", "missed"]
        assert items[0].trigger == "independent_regression" and items[0].report_sha256 is None
        assert items[1].decision_count == 2 and items[1].trigger == "distinct_failures"
        assert items[2].run_id is None
        headers = {"Authorization": "Bearer test"}
        with pytest.raises(ScopeDeniedError):
            http.get(PATH, headers=headers)
        with pytest.raises(InvalidInputError):
            http.get(
                PATH + "?limit=30", headers=headers | {"X-Potbot-Expected-Principal": PRINCIPAL}
            )


@pytest.mark.parametrize(
    "change",
    [
        {"advisory_only": False},
        {"operator_review_required": False},
        {"schedule_sha256": "b" * 64},
        {"report_sha256": None},
        {"run_id": str(UUID(int=1))},
        {"slot": True},
        {"claims": -1},
    ],
)
def test_untrusted_receipts(change):
    row = record("completed")
    row["receipt"].update(change)
    item = benchmark_reviews(Store(row), ACTOR)["items"][0]
    assert item["status"] == "unavailable" and item["run_id"] is None


@pytest.mark.parametrize("state", ["pending", "running", "failed", "completed"])
def test_jobs_without_receipt(state):
    row = record()
    row.update(job_state=state, receipt=None)
    broken = record()
    broken["job_key"] = "wrong"
    page = benchmark_reviews(Store(broken, row), ACTOR)
    assert page["omitted"] == 1
    assert page["items"][0]["status"] == ("unavailable" if state == "completed" else state)


def test_client_rejects_other_scope_duplicate_and_overflow():
    page = benchmark_reviews(Store(record()), ACTOR)
    for changes, code in [
        ({"principal_id": str(UUID(int=5))}, "scope"),
        ({"items": page["items"] * 2}, "invalid_response"),
        ({"omitted": 20}, "invalid_response"),
    ]:
        raw = json.dumps(page | changes).encode()
        with pytest.raises(NativeSettingsError) as error:
            client(lambda *args, data=raw: (200, data)).benchmarks()
        assert error.value.code == code


def example_page():
    rows = benchmark_reviews(Store(record(), record("completed", 1), record("missed", 2)), ACTOR)
    return BenchmarkPage(tuple(BenchmarkReview(**row) for row in rows["items"]), 0)


def test_review_selects_only_the_requested_source(monkeypatch, request):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PySide6.QtWidgets")
    from tests.native_qt_cleanup import dispose_qt_widgets

    app = qt.QApplication.instance() or qt.QApplication([])
    page = example_page()
    empty = benchmark_dialog(None, BenchmarkPage((), 0))
    request.addfinalizer(lambda: dispose_qt_widgets([empty]))
    assert not empty.findChild(qt.QPushButton, "inspectBenchmarkSource").isEnabled()
    calls = []

    def inspect(identity):
        calls.append(identity)
        raise NativeSettingsError("unavailable")

    widget = create_checked_research_widget(
        read=inspect, client_loader=lambda: SimpleNamespace(benchmarks=lambda: page)
    )
    request.addfinalizer(lambda: dispose_qt_widgets([widget]))

    def choose(dialog):
        table = dialog.findChild(qt.QTreeWidget)
        text = dialog.findChild(qt.QPlainTextEdit)
        calls.append(text.toPlainText())
        table.setCurrentItem(table.topLevelItem(1))
        calls.append(text.toPlainText())
        dialog.findChild(qt.QPushButton, "inspectBenchmarkSource").click()
        return dialog.result()

    monkeypatch.setattr(qt.QDialog, "exec", choose)
    widget.benchmarks.click()
    assert not widget.benchmarks.isEnabled()
    import time

    deadline = time.monotonic() + 5
    while widget.timer.isActive() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert widget.benchmarks.isEnabled()
    assert "Held for review" in calls[0] and "Comparison completed" in calls[1]
    assert calls[2:] == [page.items[1].anchor_run_id]
