"""Real Qt Connect/Use controls with synthetic API proofs, no native host claim."""

# ruff: noqa: E402
import copy
import json
import os
from datetime import timedelta
from uuid import uuid4

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.environ.get("POTBOT_REQUIRE_DESKTOP_TESTS") == "1":
    import PySide6  # noqa: F401
else:
    pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from potbot.desktop_remote_connections import create_connection_panel
from potbot.desktop_remote_use import create_remote_use_panel
from potbot.desktop_settings import native_stylesheet
from potbot.domain.serialization import content_hash
from tests.native_qt_cleanup import dispose_qt_widgets
from tests.test_remote_connections_contracts import example
from tests.unit.test_desktop_settings_qt import FixtureAPI, capture, until
from tests.unit.test_desktop_settings_qt import application as application


class ConnectionAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        context, selected, self.record, self.now = example()
        self.wire["catalogue"]["workspaceId"] = str(context.workspace_id)
        self.wire["catalogue"]["principalId"] = str(context.principal_id)
        self.preparation = {
            "requestId": selected["prepareRequestId"],
            "state": "prepared",
            "reviewSha256": selected["prepareReviewSha256"],
            "receiptSha256": selected["prepareReceiptSha256"],
            "receipt": {"manifestSha256": "23" * 32},
        }
        self.records = {}
        self.lost = False
        self.delay = False
        self.before_post = lambda value: None

    def transport(self, method, url, headers, body):
        if "/connections/requests" not in url:
            return super().transport(method, url, headers, body)
        selected = json.loads(body) if body else None
        self.calls.append((method, "connections", selected))
        if self.delay:
            self.entered.set()
            assert self.release.wait(4)
        if method == "POST":
            self.before_post(selected)
            assert headers["X-Potbot-Setup-Token"] == "fixture-setup-" * 4
            value = {
                **copy.deepcopy(self.record),
                "requestId": selected["requestId"],
                "review": selected,
                "reviewSha256": content_hash(selected),
                "state": "requested",
                "reason": "awaiting_native_operator",
                "receipt": None,
                "receiptSha256": None,
            }
            self.records.setdefault(selected["requestId"], value)
            if self.lost:
                self.lost = False
                return 503, b"PRIVATE lost reply"
            return 202, json.dumps(self.records[selected["requestId"]]).encode()
        assert "X-Potbot-Setup-Token" not in headers
        if url.endswith("/requests"):
            value = {key: self.record[key] for key in ("schema", "workspaceId", "principalId")}
            value.update(requests=list(self.records.values()), truncated=False)
        else:
            value = self.records[url.rsplit("/", 1)[1]]
        return 200, json.dumps(value).encode()


@pytest.fixture
def connect_ui(application, tmp_path):
    widgets = []
    api = ConnectionAPI()

    def make():
        panel = create_connection_panel(
            None,
            api.client(),
            api.record["principalId"],
            directory=tmp_path / "private/connections",
        )
        panel.setStyleSheet(native_stylesheet("dark"))
        panel.resize(1100, 620)
        panel.show()
        panel.set_preparation(api.preparation)
        widgets.append(panel)
        until(lambda: not panel.busy)
        return panel

    yield make, api, widgets
    dispose_qt_widgets(widgets)


def test_explicit_connect_retains_original_request_before_post_and_recovers_lost_reply(connect_ui):
    make, api, _ = connect_ui
    panel = make()
    assert not panel.connect_button.isEnabled()
    assert not any(row[0] == "POST" for row in api.calls)
    api.before_post = lambda value: (
        (_ for _ in ()).throw(AssertionError())
        if value not in panel.journal.load(api.record["workspaceId"], api.record["principalId"])
        else None
    )
    api.lost = True
    panel.confirm.setChecked(True)
    QTest.mouseClick(panel.connect_button, Qt.MouseButton.LeftButton)
    until(lambda: not panel.busy)
    original = copy.deepcopy(panel.selected)
    assert panel.progress is None and panel.resubmit_button.isEnabled()
    assert "PRIVATE" not in panel.status.toPlainText()
    QTest.qWait(80)
    assert len([row for row in api.calls if row[0] == "POST"]) == 1
    panel.invalidate_scope()
    panel.close()
    restored = make()
    assert restored.selected == original and restored.progress["state"] == "requested"
    assert len([row for row in api.calls if row[0] == "POST"]) == 1


def test_current_receipt_enables_use_and_expiry_removes_it(connect_ui):
    make, api, widgets = connect_ui
    panel = make()
    received = []
    panel.readinessChanged.connect(received.append)
    use = create_remote_use_panel(
        None,
        api.client(),
        api.record["principalId"],
        directory=panel.journal.storage.directory.with_name("runs"),
    )
    widgets.append(use)
    panel.readinessChanged.connect(use.set_connection)
    # Avoid an unrelated inventory fixture; this test checks native readiness propagation.
    use.refresh = lambda: None
    panel.selected = api.record["review"]
    panel.render_connection(api.record)
    assert received[-1]["state"] == "connected" and use.connection is not None
    capture(panel, "native-remote-connect-fixture")
    expired = copy.deepcopy(api.record)
    expired["receipt"]["observedAt"] = (api.now - timedelta(seconds=31)).isoformat()
    expired["receipt"]["expiresAt"] = (api.now - timedelta(seconds=1)).isoformat()
    expired["receiptSha256"] = content_hash(expired["receipt"])
    panel.render_connection(expired)
    panel._expire()
    assert received[-1] is None and use.connection is None
    assert not use.run_button.isEnabled()


def test_replaced_preparation_ignores_an_older_inflight_recovery(connect_ui):
    make, api, _ = connect_ui
    panel = make()
    api.delay = True
    panel.clear_preparation()
    panel.set_preparation({**api.preparation, "requestId": str(uuid4())})
    until(api.entered.is_set)
    panel.clear_preparation()
    api.release.set()
    until(lambda: not panel.busy)
    assert panel.preparation is None and panel.selected is None and panel.progress is None
    assert not panel.connect_button.isEnabled()


class UseAPI(ConnectionAPI):
    def __init__(self):
        super().__init__()
        self.run_requests = {}
        self.job_id, self.artifact_id = str(uuid4()), str(uuid4())
        self.job_state = "queued"
        self.before_run = lambda value: None
        self.item = {
            "operationId": "45" * 32,
            "operationRef": "syn://thing/fixture-tool",
            "profileSha256": "67" * 32,
            "name": "Fixture workspace tool",
            "kind": "tool",
            "version": "fixture-1",
            "installationSha256": "89" * 32,
            "environmentSha256": self.record["receipt"]["environmentSha256"],
            "inputType": "syn://type/fixture-request",
            "outputType": "syn://type/fixture-result",
            "qualification": "installed",
        }
        self.check = {
            "selectionId": str(uuid4()),
            "checkJobId": str(uuid4()),
            "bindingSha256": "ab" * 32,
            "profileSha256": self.item["profileSha256"],
            "operationId": self.item["operationId"],
            "name": self.item["name"],
            "episodeId": str(uuid4()),
            "expiresAt": self.record["receipt"]["expiresAt"],
        }

    def transport(self, method, url, headers, body):
        action = url.rsplit("/", 1)[-1]
        if action not in {"use", "runs", "run-status", "run-result"}:
            return super().transport(method, url, headers, body)
        selected = json.loads(body) if body else None
        self.calls.append((method, action, selected))
        scope = {key: self.record[key] for key in ("workspaceId", "principalId")}
        if action == "use":
            if self.delay:
                self.entered.set()
                assert self.release.wait(4)
            inventory = {
                **self.record["receipt"],
                "schema": "potbot.remote-use-inventory/1",
                "items": [self.item],
            }
            allowed = {
                "schema",
                "workspaceId",
                "principalId",
                "connectionId",
                "nodeId",
                "targetWorkspaceId",
                "environmentSha256",
                "observedAt",
                "expiresAt",
                "items",
            }
            value = {
                "schema": "potbot.remote-use/1",
                **scope,
                "connection": self.record,
                "inventory": {k: v for k, v in inventory.items() if k in allowed},
                "checks": [] if self.run_requests else [self.check],
            }
        else:
            assert selected["connectionId"] == self.record["receipt"]["connectionId"]
            if action == "runs":
                assert headers["X-Potbot-Setup-Token"] == "fixture-setup-" * 4
                self.before_run(selected)
                self.run_requests.setdefault(selected["requestId"], selected)
                if self.lost:
                    self.lost = False
                    return 503, b"PRIVATE lost run reply"
            else:
                assert "X-Potbot-Setup-Token" not in headers
                assert self.run_requests[selected["requestId"]] == selected
            if action == "run-result":
                value = {
                    "schema": "potbot.remote-use-result/1",
                    **scope,
                    "review": selected,
                    "jobId": self.job_id,
                    "artifactId": self.artifact_id,
                    "text": "Verified fixture result: café",
                    "truncated": False,
                }
            else:
                value = {
                    "schema": "potbot.remote-use-run/1",
                    **scope,
                    "review": selected,
                    "job": {
                        "id": self.job_id,
                        "episode_id": self.check["episodeId"],
                        "state": self.job_state,
                        "dispatched_at": None,
                        "result": None,
                        "error_code": None,
                    },
                }
        return (202 if action == "runs" else 200), json.dumps(value).encode()


@pytest.fixture
def use_ui(application, tmp_path):
    api, widgets = UseAPI(), []

    def make():
        panel = create_remote_use_panel(
            None, api.client(), api.record["principalId"], directory=tmp_path / "private/runs"
        )
        widgets.append(panel)
        panel.setStyleSheet(native_stylesheet("dark"))
        panel.resize(1100, 700)
        panel.show()
        panel.set_connection(api.record)
        until(lambda: not panel.busy)
        return panel

    yield make, api, widgets
    dispose_qt_widgets(widgets)


def test_use_runs_only_after_confirmation_and_retains_home_job_after_disconnect(use_ui):
    make, api, _ = use_ui
    panel = make()
    assert panel.items.topLevelItemCount() == 1 and panel.choices.count() == 1
    assert not panel.run_button.isEnabled() and not api.run_requests
    capture(panel, "native-remote-use-inventory-fixture")
    api.before_run = lambda selected: (
        None
        if selected in panel.journal.load(api.record["workspaceId"], api.record["principalId"])
        else (_ for _ in ()).throw(AssertionError("run was not retained before POST"))
    )
    panel.confirm.setChecked(True)
    QTest.mouseClick(panel.run_button, Qt.MouseButton.LeftButton)
    until(lambda: not panel.busy)
    assert panel.run_progress["job"]["id"] == api.job_id
    assert len(api.run_requests) == 1 and panel.choices.count() == 0
    panel.set_connection(None)
    assert not panel.run_button.isEnabled() and panel.status_button.isEnabled()
    api.job_state = "succeeded"
    panel.refresh_run()
    until(lambda: not panel.busy)
    assert panel.result_button.isEnabled()
    panel.result()
    until(lambda: not panel.busy)
    assert panel.output.toPlainText() == "Verified fixture result: café"
    assert len(api.run_requests) == 1
    capture(panel, "native-remote-use-result-fixture")


def test_lost_run_reply_recovers_same_request_without_an_automatic_second_run(use_ui):
    make, api, _ = use_ui
    panel = make()
    api.lost = True
    panel.confirm.setChecked(True)
    panel.launch()
    until(lambda: not panel.busy)
    retained = copy.deepcopy(panel.selected)
    assert retained and panel.run_progress is None and panel.retry_button.isEnabled()
    assert "PRIVATE" not in panel.output.toPlainText()
    panel.invalidate_scope()
    panel.close()
    restored = make()
    assert restored.selected == retained and not restored.run_button.isEnabled()
    assert len([row for row in api.calls if row[1] == "runs"]) == 1
    restored.refresh_run()
    until(lambda: not restored.busy)
    assert restored.run_progress["job"]["id"] == api.job_id
    assert len([row for row in api.calls if row[1] == "runs"]) == 1


def test_connection_loss_discards_a_delayed_inventory_response(use_ui):
    make, api, _ = use_ui
    panel = make()
    api.delay = True
    panel.refresh()
    until(api.entered.is_set)
    panel.set_connection(None)
    api.release.set()
    until(lambda: not panel.busy)
    assert panel.view is None and panel.items.topLevelItemCount() == 0
    assert panel.choices.count() == 0 and not panel.run_button.isEnabled()
