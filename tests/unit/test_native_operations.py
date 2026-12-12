"""Native operations use the same scoped jobs, checks and artifact ranges as web."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from potbot.api.native_operations import OperationError, Operations
from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient
from potbot.domain.operation_workbench import CHECK_SCHEMA, SCHEMA, request_digest
from potbot.domain.serialization import content_hash

OP = "a" * 64
WORK, USER, EP, REV, CHECK, RUN, FILE = (str(uuid4()) for _ in range(7))
ITEM = {
    "id": OP,
    "kind": "model",
    "name": "Example",
    "reference": "model:example",
    "state": "installed_unqualified",
}
CONTENT = b"x" * 262145


class Server:
    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.calls: list[tuple[str, dict[str, str], bytes | None]] = []
        self.session = Operations(
            NativeSettingsClient(
                NativeConnection(
                    WORK,
                    "Home",
                    "http://127.0.0.1:8765",
                    "t" * 64,
                    principal_id=USER,
                    setup=lambda: "s" * 64,
                ),
                self.send,
            )
        )

    def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        self.calls.append((url, headers, body))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return reply, b"secret error details"
        return (202 if url.endswith(("/checks", "/runs")) else 200), json.dumps(
            {"workspaceId": WORK, "principalId": USER, "operationId": OP, "schema": SCHEMA, **reply}
        ).encode()

    def setup(self) -> str:
        self.replies.append(contract())
        request = json.loads(self.session.select(ITEM))
        request["episode_id"] = EP
        request["input"]["prompt"] = "Summarise"
        return json.dumps(request)


def contract() -> dict[str, Any]:
    return {
        **ITEM,
        "supported": True,
        "jobType": "model.generate",
        "reasonCodes": ["worker_check_required"],
    }


def job(check: bool = False, state: str = "running") -> dict[str, Any]:
    return {
        "job": {
            "id": CHECK if check else RUN,
            "episode_id": EP,
            "owner_principal_id": USER,
            "contract_revision_id": REV,
            "operation_check_id": None if check else CHECK,
            "job_type": "operation.check" if check else "model.generate",
            "state": state,
            "progress": {"stage": "working"},
        }
    }


def report(draft: str, age: int = 0, eligible: bool = True) -> dict[str, Any]:
    when = datetime.now(UTC) - timedelta(seconds=age + 1)
    bindings = {"requestSha256": request_digest(json.loads(draft)), "contractRevisionId": REV}
    reply = job(True, "succeeded")
    reply["job"]["result"] = {
        "operation_check": {
            "schema": CHECK_SCHEMA,
            "operationId": OP,
            "eligible": eligible,
            "checks": [{"code": "route", "status": "passed" if eligible else "blocked"}],
            "bindings": bindings,
            "bindingSha256": content_hash(bindings),
            "checkedAt": when.isoformat(),
            "expiresAt": (when + timedelta(seconds=90)).isoformat(),
        }
    }
    return reply


def test_exact_launch_retry_and_cancel() -> None:
    server = Server()
    session = server.session
    draft = server.setup()
    server.replies.extend(
        [job(True), report(draft), TimeoutError(), job(), job(False, "cancelling")]
    )
    session.mutate("checks", draft, confirmed=True)
    assert not session.usable(draft)
    session.inspect(CHECK)
    assert session.usable(draft)
    assert not session.usable(draft.replace("Summarise", "Altered"))
    with pytest.raises(OperationError):
        session.mutate("runs", draft, confirmed=False)
    with pytest.raises(TimeoutError):
        session.mutate("runs", draft, confirmed=True)
    with pytest.raises(OperationError):
        session.mutate("checks", draft, confirmed=True)
    session.mutate("retry", "", confirmed=True)
    assert server.calls[-1] == server.calls[-2]
    url, headers, body = server.calls[-1]
    assert url.endswith("/runs") and headers["X-Potbot-Setup-Token"] == "s" * 64
    assert body and json.loads(body) == {
        "request": json.loads(draft),
        "confirm": True,
        "checkJobId": CHECK,
    }
    session.mutate("cancel", "", confirmed=True)
    assert server.calls[-1][0].endswith(f"/jobs/{RUN}/cancel")
    assert "X-Potbot-Setup-Token" not in server.calls[-1][1]
    assert session.job["state"] == "cancelling"


def test_stale_blocked_and_wrong_identity() -> None:
    server = Server()
    draft = server.setup()
    session = server.session
    server.replies.extend(
        [
            report(draft, 100),
            report(draft, eligible=False),
            {**job(), "principalId": EP},
            job(),
            403,
        ]
    )
    for _ in range(2):
        session.inspect(CHECK)
        assert not session.usable(draft)
        with pytest.raises(OperationError):
            session.mutate("runs", draft, confirmed=True)
    for _ in range(2):
        with pytest.raises(OperationError):
            session.inspect(CHECK)
    with pytest.raises(OperationError, match="403"):
        session.mutate("checks", draft, confirmed=True)
    assert session.pending is None
    for change in (
        draft.replace("example", "other"),
        draft.replace('"max_output_tokens": 256', '"max_output_tokens": 0'),
        draft.replace("Summarise", ""),
    ):
        with pytest.raises(OperationError):
            session.mutate("checks", change, confirmed=True)


def test_download_verifies_ranges_and_preserves_files(tmp_path: Path) -> None:
    server = Server()
    server.setup()
    session = server.session
    reply = job(False, "succeeded")
    reply["job"]["result"] = {"artifact_id": FILE}
    meta = {
        "id": FILE,
        "bytes": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
        "mediaType": "text/plain",
    }
    first = {
        "artifact": meta,
        "offset": 0,
        "nextOffset": 262144,
        "dataBase64": base64.b64encode(CONTENT[:-1]).decode(),
    }
    last = {"artifact": meta, "offset": 262144, "nextOffset": None, "dataBase64": "eA=="}
    server.replies.extend(
        [
            reply,
            {**reply, "artifact": meta, "output": "answer", "truncated": False},
            first,
            {**last, "dataBase64": "eg=="},
            first,
            last,
        ]
    )
    session.inspect(RUN)
    session.read_result()
    output = tmp_path / "output.txt"
    with pytest.raises(OperationError):
        session.save(output, artifact=True)
    assert not output.exists()
    session.save(output, artifact=True)
    with pytest.raises(FileExistsError):
        session.save(output, artifact=False)
    assert output.read_bytes() == CONTENT


def test_qt_checks_and_launches_only_after_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PySide6.QtWidgets")
    from potbot.api.native_operations_qt import create_operations_widget

    app = qt.QApplication.instance() or qt.QApplication([])
    server = Server()
    draft = server.setup()
    server.replies.extend(
        [
            {"schema": "potbot-operation-catalogue/v1", "items": [ITEM], "nextCursor": None},
            contract(),
            report(draft),
            job(),
        ]
    )
    panel = create_operations_widget(None, lambda: server.session)

    def wait() -> None:
        end = time.monotonic() + 5
        while panel.timer.isActive() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert not panel.timer.isActive()

    try:
        panel.find_button.click()
        wait()
        panel.open_op.click()
        wait()
        panel.draft.setPlainText(draft)
        assert not panel.launch.isEnabled()
        panel.ask = lambda text: True
        panel.check.click()
        wait()
        assert panel.launch.isEnabled()
        panel.ask = lambda text: False
        panel.launch.click()
        assert len(server.replies) == 1
        panel.ask = lambda text: True
        panel.launch.click()
        wait()
        assert panel.identity.text() == RUN and panel.cancel.isEnabled()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
