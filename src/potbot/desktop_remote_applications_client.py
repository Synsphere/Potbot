"""Allowlisted native application responses using the shared authenticated client."""

from __future__ import annotations

import base64
from typing import Any

from potbot.desktop_settings_client import (
    NativeSettingsClient,
    NativeSettingsError,
    _date,
    _hash,
    _integer,
    _text,
    _token,
    _uuid,
)
from potbot.domain.remote_applications import review, session


class RemoteApplicationsClient:
    def __init__(
        self, client: NativeSettingsClient, principal: str, connection: dict[str, Any]
    ) -> None:
        self.client, self.principal, self.connection = client, _uuid(principal), connection

    def scope(self, value: Any) -> None:
        if (
            type(value) is not dict
            or value.get("workspaceId") != self.client.connection.workspace_id
            or value.get("principalId") != self.principal
        ):
            raise NativeSettingsError("scope")

    def read(self) -> dict[str, Any]:
        try:
            self.client.read("catalogue", self.principal)
            raw = self.client._call(
                "remote_use", request_id=self.connection["requestId"], subresource="applications"
            )
            self.scope(raw)
            if (
                set(raw)
                != {
                    "schema",
                    "workspaceId",
                    "principalId",
                    "connectionRequestId",
                    "connectionId",
                    "nodeId",
                    "profileSha256",
                    "environmentSha256",
                    "guiEpoch",
                    "maxSessionSeconds",
                    "recipes",
                    "sessions",
                    "permissions",
                }
                or raw["schema"] != "potbot.remote-applications/1"
                or raw["connectionRequestId"] != self.connection["requestId"]
                or raw["connectionId"] != self.connection["receipt"]["connectionId"]
                or raw["nodeId"] != self.connection["nodeId"]
                or type(raw["recipes"]) is not list
                or len(raw["recipes"]) > 32
                or type(raw["sessions"]) is not list
                or len(raw["sessions"]) > 32
                or type(raw["permissions"]) is not list
                or raw["permissions"] != sorted(set(raw["permissions"]))
                or not set(raw["permissions"])
                <= {"apps.launch", "apps.view", "apps.input", "apps.terminate"}
                or not 60 <= _integer(raw["maxSessionSeconds"]) <= 86400
            ):
                raise ValueError
            for name in ("profileSha256", "environmentSha256"):
                _hash(raw[name])
            _uuid(raw["guiEpoch"])
            recipes = []
            for item in raw["recipes"]:
                if set(item) != {"operationId", "name", "version", "installationSha256"}:
                    raise ValueError
                recipes.append(
                    {
                        "operationId": _hash(item["operationId"]),
                        "name": _text(item["name"]),
                        "version": _text(item["version"]),
                        "installationSha256": _hash(item["installationSha256"]),
                    }
                )
            sessions = [session(item) for item in raw["sessions"]]
            if len({r["operationId"] for r in recipes}) != len(recipes) or len(
                {r["sessionId"] for r in sessions}
            ) != len(sessions):
                raise ValueError
            return {**raw, "recipes": recipes, "sessions": sessions}
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None

    def command(self, value: Any, *, status: bool = False) -> dict[str, Any]:
        try:
            selected = review(value)
            if selected["nodeId"] != self.connection["nodeId"]:
                raise NativeSettingsError("scope")
            self.client.read("catalogue", self.principal)
            raw = self.client._call(
                "remote_use",
                "POST",
                selected,
                request_id=selected["connectionRequestId"],
                subresource="application-status" if status else "application-commands",
            )
            self.scope(raw)
            if (
                set(raw) != {"schema", "workspaceId", "principalId", "review", "session"}
                or raw["schema"] != "potbot.remote-application-result/1"
                or raw["review"] != selected
            ):
                raise ValueError
            result = session(raw["session"])
            expected = (
                selected["requestId"] if selected["action"] == "launch" else selected["sessionId"]
            )
            if result["sessionId"] != expected:
                raise ValueError
            return {**raw, "session": result}
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None

    def viewer(self, operation: str, value: Any) -> dict[str, Any]:
        try:
            if operation not in {"open", "input", "exchange", "detach"}:
                raise ValueError
            if operation == "open":
                self.client.read("catalogue", self.principal)
            raw = self.client._call(
                "remote_use",
                "POST",
                value,
                request_id=self.connection["requestId"],
                subresource="application-view-" + operation,
            )
            self.scope(raw)
            if (
                set(raw)
                != {"schema", "workspaceId", "principalId", "connectionRequestId", "result"}
                or raw["schema"] != "potbot.remote-application-viewer/1"
                or raw["connectionRequestId"] != self.connection["requestId"]
            ):
                raise ValueError
            result = raw["result"]
            if operation == "open":
                if (
                    set(result)
                    != {"streamId", "guiEpoch", "token", "expiresAt", "connectionId", "viewOnly"}
                    or result["viewOnly"] is not True
                    or result["guiEpoch"] != value["guiEpoch"]
                    or result["connectionId"] != self.connection["receipt"]["connectionId"]
                ):
                    raise ValueError
                _token(result["token"])
                _uuid(result["guiEpoch"])
            elif operation == "detach":
                if (
                    set(result) != {"streamId", "state", "applicationsStopped"}
                    or result["state"] != "detached"
                    or result["applicationsStopped"] is not False
                ):
                    raise ValueError
            else:
                expected = {"streamId", "guiEpoch", "sequence", "viewOnly", "expiresAt"}
                if operation == "exchange":
                    expected |= {"data", "more"}
                if set(result) != expected or type(result["viewOnly"]) is not bool:
                    raise ValueError
                _uuid(result["guiEpoch"])
                _integer(result["sequence"])
                if operation == "exchange" and (
                    not isinstance(result["data"], str)
                    or len(result["data"]) > 5464
                    or len(base64.b64decode(result["data"], validate=True)) > 4096
                    or type(result["more"]) is not bool
                ):
                    raise ValueError
            _uuid(result["streamId"])
            if operation != "open" and result["streamId"] != value["streamId"]:
                raise ValueError
            if operation != "detach":
                _date(result["expiresAt"])
            return dict(result)
        except NativeSettingsError:
            raise
        except Exception:
            raise NativeSettingsError("invalid_response") from None
