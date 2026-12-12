"""Home operation workbench session for the native client. No local job store."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from potbot.api.workbench_transport import workbench_request
from potbot.desktop_settings_client import NativeSettingsClient, _json, _token, load_native_clients
from potbot.domain.operation_workbench import (
    MAX_INPUT_BYTES,
    SCHEMA,
    canonical_uuid,
    operation_id,
    parse_check_report,
    parse_request,
    report_time,
    request_digest,
)

ACTIVE = ("queued", "running", "cancelling")
FINAL = ("succeeded", "failed", "cancelled", "indeterminate")
Row = dict[str, Any]


class OperationError(Exception):
    """Only fixed, public messages reach the panel."""


def require(ok: bool) -> None:
    if not ok:
        raise OperationError(
            "Home returned inconsistent operation data. Refresh before continuing."
        )


def home() -> NativeSettingsClient:
    return next(client for client in load_native_clients() if client.connection.principal_id)


class Operations:
    def __init__(self, client: NativeSettingsClient) -> None:
        self.client = client
        self.contract: Row = {}
        self.job: Row = {}
        self.result: Row = {}
        self.pending: tuple[str, bytes, str] | None = None
        require(client.connection.principal_id is not None)

    def _call(self, path: str, body: bytes | None = None, key: str = "") -> Row:
        c = self.client.connection
        headers = {
            "Authorization": "Bearer " + c.token,
            "Accept": "application/json",
            "X-Potbot-Workspace": c.workspace_id,
            "X-Potbot-Expected-Principal": str(c.principal_id),
        }
        if body is not None:
            headers.update(
                {"Origin": c.origin, "Content-Type": "application/json", "Idempotency-Key": key}
            )
            if not path.endswith("/cancel"):
                headers["X-Potbot-Setup-Token"] = _token(c.setup())
            self.pending = (path, body, key)
        status, raw = workbench_request(
            self.client.transport,
            "GET" if body is None else "POST",
            c.base + "/v1/ui/operations" + path,
            headers,
            body,
        )
        if status != (202 if path.endswith(("/checks", "/runs")) else 200):
            if status in (400, 401, 403, 404, 409, 422):
                self.pending = None
                raise OperationError(
                    f"Home declined this request (HTTP {status}). Check access, budget and current job state."
                )
            raise OperationError("No confirmed response from Home. Reconnect to the service.")
        data: Row = _json(raw)
        require(
            isinstance(data, dict)
            and data["workspaceId"] == c.workspace_id
            and data["principalId"] == c.principal_id
        )
        if path.startswith("?"):
            require(data["schema"] == "potbot-operation-catalogue/v1")
        else:
            require(data["schema"] == SCHEMA and data["operationId"] == path.split("/")[1])
        return data

    def search(self, query: str, cursor: str = "") -> Row:
        require(self.pending is None)
        args = {"q": query, "limit": "25"}
        if cursor:
            args["after"] = cursor
        data = self._call("?" + urlencode(args))
        require(isinstance(data["items"], list) and len(data["items"]) <= 25)
        for item in data["items"]:
            operation_id(item["id"])
            require(all(isinstance(item[k], str) for k in ("name", "kind", "state", "reference")))
        return data

    def select(self, item: Row) -> str:
        require(self.pending is None)
        contract = self._call("/" + operation_id(item["id"]) + "/contract")
        require(contract["reference"] == item["reference"] and type(contract["supported"]) is bool)
        request: Row = {"episode_id": "", "job_type": contract["jobType"], "selected_models": []}
        if contract["supported"]:
            if contract["jobType"] == "model.generate":
                request["selected_models"] = [
                    {
                        "model": contract["reference"].removeprefix("model:"),
                        "provider": "ollama",
                        "role": "reasoning",
                    }
                ]
                request["input"] = {"prompt": "", "max_output_tokens": 256, "timeout_seconds": 120}
            else:
                require(contract["jobType"] == "cog.execute")
                request["input"] = {
                    "operation_ref": contract["executionReference"],
                    "agent_id": "",
                    "repository_state_id": "",
                    "profile_sha256": "",
                    "type_ref": "",
                    "value": {},
                }
        self.contract, self.job, self.result = contract, {}, {}
        return json.dumps(request, indent=2) if contract["supported"] else ""

    def _request(self, draft: str) -> Row:
        try:
            request = _json(draft.encode(), response_limit=MAX_INPUT_BYTES * 2)
            spec = parse_request(request)
            require(
                spec.job_type == self.contract["jobType"] and self.contract["supported"] is True
            )
            if spec.job_type == "model.generate":
                fields = spec.input
                require(
                    set(fields) == {"prompt", "max_output_tokens", "timeout_seconds"}
                    and isinstance(fields["prompt"], str)
                    and bool(fields["prompt"].strip())
                    and type(fields["max_output_tokens"]) is int
                    and 1 <= fields["max_output_tokens"] <= 131072
                    and type(fields["timeout_seconds"]) is int
                    and 1 <= fields["timeout_seconds"] <= 3600
                )
                require(
                    len(spec.selected_models) == 1
                    and "model:" + spec.selected_models[0]["model"] == self.contract["reference"]
                )
            else:
                require(spec.input["operation_ref"] == self.contract["executionReference"])
            return spec.to_dict()
        except Exception:
            raise OperationError(
                "Complete the JSON fields with an active episode UUID and valid inputs for this operation."
            ) from None

    def _validate(self, data: Row, expected: str = "") -> Row:
        job: Row = data["job"]
        canonical_uuid(job["id"])
        canonical_uuid(job["episode_id"])
        canonical_uuid(job["contract_revision_id"])
        require(
            (not expected or job["id"] == expected)
            and job["owner_principal_id"] == self.client.connection.principal_id
            and job["state"] in ACTIVE + FINAL
        )
        if job["job_type"] == "operation.check":
            require(job["operation_check_id"] is None)
            if job["state"] == "succeeded":
                report = parse_check_report(job["result"]["operation_check"])
                require(
                    report["operationId"] == self.contract["operationId"]
                    and report["bindings"]["contractRevisionId"] == job["contract_revision_id"]
                )
        else:
            require(job["job_type"] == self.contract["jobType"])
            canonical_uuid(job["operation_check_id"])
        return job

    def usable(self, draft: str) -> bool:
        if (
            self.pending
            or self.job.get("job_type") != "operation.check"
            or self.job["state"] != "succeeded"
        ):
            return False
        report = self.job["result"]["operation_check"]
        try:
            return bool(
                report["eligible"]
                and report_time(report["checkedAt"])
                <= datetime.now(UTC)
                < report_time(report["expiresAt"])
                and request_digest(self._request(draft)) == report["bindings"]["requestSha256"]
            )
        except OperationError:
            return False

    def _path(self) -> str:
        return "/" + operation_id(self.contract["operationId"]) + "/jobs/"

    def inspect(self, identity: str) -> None:
        require(self.pending is None)
        self.job = self._validate(
            self._call(self._path() + str(canonical_uuid(identity))), identity
        )
        self.result = {}

    def mutate(self, action: str, draft: str, *, confirmed: bool) -> None:
        require(confirmed is True)
        if action == "retry":
            require(self.pending is not None)
            if self.pending is None:
                return
            path, body, key = self.pending
        else:
            require(self.pending is None)
            path = "/" + operation_id(self.contract["operationId"]) + "/"
            if action == "checks":
                payload = self._request(draft)
                path += action
            elif action == "runs":
                if not self.usable(draft):
                    raise OperationError("Check this exact request again before launch.")
                payload = {
                    "checkJobId": self.job["id"],
                    "request": self._request(draft),
                    "confirm": True,
                }
                path += action
            else:
                require(action == "cancel" and self.job["state"] in ACTIVE[:2])
                path = self._path() + self.job["id"] + "/cancel"
                payload = {"confirm": True}
            body, key = json.dumps(payload, allow_nan=False).encode(), "workbench:" + str(uuid4())
        response = self._call(path, body, key)
        job = self._validate(response, self.job["id"] if path.endswith("/cancel") else "")
        if not path.endswith("/cancel"):
            sent = _json(body)
            check = path.endswith("/checks")
            request = sent if check else sent["request"]
            require(
                job["episode_id"] == request["episode_id"]
                and job["job_type"] == ("operation.check" if check else self.contract["jobType"])
            )
            if not check:
                require(
                    job["operation_check_id"] == sent["checkJobId"]
                    and job["contract_revision_id"] == self.job["contract_revision_id"]
                )
        self.job, self.result, self.pending = job, {}, None

    def read_result(self) -> None:
        require(self.pending is None and self.job["state"] in FINAL)
        identity = self.job["id"]
        data = self._call(self._path() + identity + "/result")
        job = self._validate(data, identity)
        require(
            job["state"] == self.job["state"]
            and isinstance(data["output"], str)
            and type(data["truncated"]) is bool
        )
        meta = data["artifact"]
        if meta is not None:
            canonical_uuid(meta["id"])
            operation_id(meta["sha256"])
            require(
                meta["id"] == job["result"]["artifact_id"]
                and type(meta["bytes"]) is int
                and meta["bytes"] >= 0
            )
        self.result = data

    def save(self, destination: Path, *, artifact: bool) -> None:
        require(self.pending is None and self.result["job"]["id"] == self.job["id"])
        if artifact:
            meta = self.result["artifact"]
            if meta["bytes"] > 64 * 1024 * 1024:
                raise OperationError("Native downloads are limited to 64 MiB.")
            content = bytearray()
            while len(content) < meta["bytes"]:
                offset = len(content)
                size = min(262144, meta["bytes"] - offset)
                page = self._call(
                    self._path() + self.job["id"] + f"/artifact?offset={offset}&length={size}"
                )
                require(page["artifact"] == meta and page["offset"] == offset)
                chunk = base64.b64decode(page["dataBase64"], validate=True)
                require(len(chunk) == size)
                content.extend(chunk)
                require(
                    page["nextOffset"] == (len(content) if len(content) < meta["bytes"] else None)
                )
            require(hashlib.sha256(content).hexdigest() == meta["sha256"])
        else:
            require(self.result["truncated"] is False)
            content = bytearray(self.result["output"].encode())
        with destination.open("xb") as stream:
            try:
                stream.write(content)
                stream.flush()
            except OSError:
                stream.close()
                destination.unlink(missing_ok=True)
                raise
