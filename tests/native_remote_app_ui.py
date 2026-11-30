"""Synthetic owner API records for native application-control/graphics fixtures."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from uuid import uuid4

from tests.unit.test_desktop_settings_qt import FixtureAPI


class ApplicationAPI(FixtureAPI):
    def __init__(self):
        super().__init__()
        self.connection = {
            "requestId": str(uuid4()),
            "nodeId": str(uuid4()),
            "receipt": {"connectionId": str(uuid4())},
        }
        self.view = {
            "schema": "potbot.remote-applications/1",
            **{key: self.wire["catalogue"][key] for key in ("workspaceId", "principalId")},
            "connectionRequestId": self.connection["requestId"],
            "connectionId": self.connection["receipt"]["connectionId"],
            "nodeId": self.connection["nodeId"],
            "profileSha256": "12" * 32,
            "environmentSha256": "34" * 32,
            "guiEpoch": str(uuid4()),
            "maxSessionSeconds": 3600,
            "recipes": [
                {
                    "operationId": "56" * 32,
                    "installationSha256": "78" * 32,
                    "name": "Fixture application",
                    "version": "1.0",
                }
            ],
            "sessions": [],
            "permissions": ["apps.input", "apps.launch", "apps.terminate", "apps.view"],
        }
        self.commands = {}
        self.lost = False
        self.before_post = lambda value: None

    def transport(self, method, url, headers, body):
        resource = url.rsplit("/", 1)[-1]
        if resource not in {"applications", "application-commands", "application-status"}:
            return super().transport(method, url, headers, body)
        value = json.loads(body) if body else None
        self.calls.append((method, resource, value))
        if resource == "applications":
            return 200, json.dumps(copy.deepcopy(self.view)).encode()
        if resource == "application-commands":
            self.before_post(value)
            assert headers["X-Potbot-Setup-Token"] == "fixture-setup-" * 4
            assert headers["Origin"] == "http://127.0.0.1:3100"
            if value["action"] == "launch":
                if value["requestId"] not in self.commands:
                    now = datetime.now(UTC).isoformat()
                    session = {
                        "sessionId": value["requestId"],
                        "state": "running",
                        "sequence": 1,
                        "pid": 4242,
                        "reason": "original_application_running",
                        "createdAt": now,
                        "updatedAt": now,
                        **{
                            key: value[key]
                            for key in (
                                "operationId",
                                "installationSha256",
                                "environmentSha256",
                                "guiEpoch",
                            )
                        },
                    }
                    self.view["sessions"].append(session)
                else:
                    session = self.commands[value["requestId"]]["session"]
            else:
                session = next(
                    item
                    for item in self.view["sessions"]
                    if item["sessionId"] == value["sessionId"]
                )
                session.update(
                    state="closed",
                    pid=None,
                    sequence=session["sequence"] + 1,
                    reason="owner_requested_stop",
                )
            result = {
                "schema": "potbot.remote-application-result/1",
                **{key: self.wire["catalogue"][key] for key in ("workspaceId", "principalId")},
                "review": value,
                "session": session,
            }
            self.commands[value["requestId"]] = result
            if self.lost:
                self.lost = False
                return 503, b"PRIVATE synthetic lost acknowledgement"
        else:
            assert "X-Potbot-Setup-Token" not in headers
            result = self.commands[value["requestId"]]
        return 200, json.dumps(copy.deepcopy(result)).encode()
