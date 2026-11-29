"""Project native inventory and launch existing approved selected-task jobs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from potbot.controller.jobs import JobService
from potbot.controller.live_configuration import require_owner
from potbot.controller.remote_connections import load_request, status
from potbot.controller.task_execution import TaskExecutionService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_use import inventory, run_review
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database


class RemoteUse:
    def __init__(self, database: Database, *, tasks: Any = None) -> None:
        self.database = database
        self.tasks = tasks or TaskExecutionService(database)

    def result(self, context: WorkspaceContext, value: Any) -> dict[str, Any]:
        selected = run_review(value)
        retained = self.run_status(context, selected)
        if retained is None:
            raise ScopeDeniedError("No retained Home job result is available")
        result = self.tasks.result(
            context, UUID(selected["selectionId"]), UUID(retained["job"]["id"])
        )
        raw = result["artifactText"]
        text = result["output"]
        if raw is not None:
            import json

            try:
                typed = json.loads(raw)
                content = typed["value"]
                text = (
                    content["text"]
                    if isinstance(content, dict) and isinstance(content.get("text"), str)
                    else json.dumps(content, indent=2, ensure_ascii=False)
                )
            except (ValueError, KeyError, TypeError):
                text = raw
        return {
            "schema": "potbot.remote-use-result/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "review": selected,
            "jobId": retained["job"]["id"],
            "text": text[:65536],
            "truncated": result["truncated"] or result["artifactTruncated"] or len(text) > 65536,
            "artifactId": result["artifact"]["id"] if result["artifact"] else None,
        }

    def _inventory(
        self, context: WorkspaceContext, request_id: str
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            progress = status(connection, context, load_request(connection, context, request_id))
            if progress["state"] != "connected":
                raise ScopeDeniedError(
                    "Connect and freshly qualify this node before using remote capabilities"
                )
            row = connection.execute(
                "SELECT * FROM remote_connection_inventory WHERE workspace_id=%s AND request_id=%s "
                "AND principal_id=%s ORDER BY sequence DESC LIMIT 1",
                (context.workspace_id, UUID(request_id), context.principal_id),
            ).fetchone()
        if not row:
            return progress, None
        selected = inventory(row["inventory"], context, progress)
        if (
            str(row["connection_id"]) != selected["connectionId"]
            or str(row["node_id"]) != selected["nodeId"]
            or row["inventory_sha256"] != content_hash(selected)
        ):
            raise ScopeDeniedError("Native inventory changed outside its connection receipt")
        if (
            not datetime.fromisoformat(selected["observedAt"])
            <= datetime.now(UTC)
            < datetime.fromisoformat(selected["expiresAt"])
        ):
            return progress, None
        return progress, selected

    def read(self, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
        progress, observed = self._inventory(context, request_id)
        choices = []
        if observed:
            profiles = sorted({item["profileSha256"] for item in observed["items"]})
            with self.database.transaction(context) as connection:
                rows = connection.execute(
                    "SELECT id,task_selection_id,result FROM jobs WHERE workspace_id=%s AND owner_principal_id=%s "
                    "AND job_type='operation.check' AND state='succeeded' AND task_selection_id IS NOT NULL "
                    "AND task_execution_binding->'request'->'input'->>'profile_sha256'=ANY(%s) "
                    "AND NOT EXISTS(SELECT 1 FROM jobs run WHERE run.workspace_id=jobs.workspace_id AND run.operation_check_id=jobs.id) "
                    "ORDER BY created_at DESC,id LIMIT 50",
                    (context.workspace_id, context.principal_id, profiles),
                ).fetchall()
            for row in rows:
                try:
                    binding = self.tasks.execution_binding(context, row["id"])
                    request = binding["request"]["input"]
                    item = next(
                        item
                        for item in observed["items"]
                        if item["profileSha256"] == request["profile_sha256"]
                        and item["operationRef"] == request["operation_ref"]
                    )
                    from potbot.domain.operation_workbench import parse_check_report

                    report = parse_check_report(row["result"]["operation_check"])
                    if not report["eligible"] or datetime.fromisoformat(
                        report["expiresAt"]
                    ) <= datetime.now(UTC):
                        continue
                    choices.append(
                        {
                            "selectionId": str(row["task_selection_id"]),
                            "checkJobId": str(row["id"]),
                            "bindingSha256": binding["sha256"],
                            "profileSha256": item["profileSha256"],
                            "operationId": item["operationId"],
                            "name": item["name"],
                            "episodeId": binding["taskBinding"]["episodeId"],
                            "expiresAt": report["expiresAt"],
                        }
                    )
                except (
                    ValueError,
                    KeyError,
                    StopIteration,
                    ScopeDeniedError,
                    RevisionConflictError,
                ):
                    continue
        return {
            "schema": "potbot.remote-use/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "connection": progress,
            "inventory": observed,
            "checks": choices,
        }

    def launch(
        self, context: WorkspaceContext, request_id: str, value: Any, setup_token: str
    ) -> dict[str, Any]:
        selected = run_review(value)
        if selected["connectionRequestId"] != request_id:
            raise ScopeDeniedError("Remote task review belongs to another connection")
        # Retrying a lost reply reconciles the existing Home job before any
        # fresh-route requirement can hide that committed result.
        retained = self.run_status(context, selected, missing_ok=True)
        if retained is not None:
            return retained
        progress, observed = self._inventory(context, request_id)
        if (
            observed is None
            or progress["receipt"]["connectionId"] != selected["connectionId"]
            or progress["nodeId"] != selected["nodeId"]
        ):
            raise RevisionConflictError(
                "Remote connection changed; refresh the native inventory and task check"
            )
        binding = self.tasks.execution_binding(context, UUID(selected["checkJobId"]))
        request = binding["request"]["input"]
        if (
            binding["selectionId"] != selected["selectionId"]
            or binding["sha256"] != selected["bindingSha256"]
            or request["profile_sha256"] != selected["profileSha256"]
            or not any(
                item["operationId"] == selected["operationId"]
                and item["profileSha256"] == selected["profileSha256"]
                and item["operationRef"] == request["operation_ref"]
                for item in observed["items"]
            )
        ):
            raise ScopeDeniedError(
                "The checked task does not select this exact node and native installation"
            )
        self.tasks.launch(
            context,
            UUID(selected["selectionId"]),
            UUID(selected["checkJobId"]),
            selected["bindingSha256"],
            "remote-use:" + selected["requestId"],
            setup_token=setup_token,
        )
        result = self.run_status(context, selected)
        assert result is not None
        return result

    def run_status(
        self, context: WorkspaceContext, value: Any, *, missing_ok: bool = False
    ) -> dict[str, Any] | None:
        selected = run_review(value)
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            row = connection.execute(
                "SELECT result FROM command_results WHERE workspace_id=%s AND principal_id=%s "
                "AND operation='submit_api_job' AND idempotency_key=%s",
                (context.workspace_id, context.principal_id, "remote-use:" + selected["requestId"]),
            ).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise ScopeDeniedError("No committed Home job was found for this retained request")
        job_id = UUID(row["result"]["id"])
        binding = self.tasks.execution_binding(context, job_id)
        if (
            binding["selectionId"] != selected["selectionId"]
            or binding["sha256"] != selected["bindingSha256"]
            or binding["request"]["input"]["profile_sha256"] != selected["profileSha256"]
        ):
            raise ScopeDeniedError("Retained Home job differs from the original reviewed selection")
        job = JobService(self.database).inspect(context, job_id)
        return {
            "schema": "potbot.remote-use-run/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "review": selected,
            "job": {
                key: job[key]
                for key in ("id", "state", "episode_id", "dispatched_at", "result", "error_code")
            },
        }
