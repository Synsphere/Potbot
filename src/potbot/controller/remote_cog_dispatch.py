"""Remote execution through the existing leased Cog jobs and budget settlement."""

from __future__ import annotations

import base64
import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    IndeterminateExecutionError,
    OperationCancelledError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.jobs import CogJobInput, JobLease
from potbot.domain.remote_execution import envelope
from potbot.domain.remote_workspaces import WorkspaceControlGrant
from potbot.domain.serialization import canonical_json, content_hash
from potbot.domain.syn import type_identity
from potbot.models.native_results import parse_native_result, validate_native_request
from potbot.models.registry import DeploymentSpec
from potbot.syn_release.native_client import native_client
from potbot.tools.native_workspace_executor import NativeOperation


@dataclass(frozen=True)
class RemoteCogOperation:
    operation_ref: str
    input_type_ref: str
    output_type_ref: str
    native: NativeOperation
    repository_sha256: str
    model_deployment: DeploymentSpec | None = None

    @property
    def binding(self) -> RemoteCogOperation:
        # The shared operation-check API inspects canonical ports. It does not
        # deserialize or infer a sandbox operation from this native binding.
        return self


class RemoteWorkRoute(Protocol):
    carrier: Any

    @property
    def last_proof(self) -> dict[str, Any] | None: ...

    def observe(self) -> Any: ...

    def call(self, method: str, params: dict[str, Any]) -> Any: ...


class RemoteCogDispatcher:
    def __init__(
        self,
        *,
        route: RemoteWorkRoute,
        operations: tuple[RemoteCogOperation, ...],
        profile_sha256: str,
        agents: frozenset[UUID],
        actor: WorkspaceContext,
        target_workspace_id: UUID,
        target_node_id: UUID,
        source_node_id: UUID,
        grant: Callable[[], WorkspaceControlGrant],
        artifacts: Any,
    ) -> None:
        self.route, self.profile_hash, self.agents, self.actor = (
            route,
            profile_sha256,
            agents,
            actor,
        )
        self.target_workspace, self.target_node, self.source_node = (
            target_workspace_id,
            target_node_id,
            source_node_id,
        )
        self.current_grant, self.artifacts = grant, artifacts
        self.operations = {item.operation_ref: item for item in operations}
        if not self.operations or len(self.operations) != len(operations) or not agents:
            raise ScopeDeniedError(
                "Remote Cog profile requires distinct installed operations and explicit Agents"
            )

    def _prepare(
        self, jobs: Any, actor: WorkspaceContext, lease: JobLease
    ) -> tuple[CogJobInput, RemoteCogOperation, dict[str, Any]]:
        request = CogJobInput.parse(lease.input)
        operation = self.operations.get(request.operation_ref)
        if (
            actor != self.actor
            or request.profile_sha256 != self.profile_hash
            or request.agent_id not in self.agents
            or operation is None
            or type_identity(request.type_ref) != type_identity(operation.input_type_ref)
        ):
            raise ScopeDeniedError(
                "Remote job differs from the installed source, Agent or canonical ports"
            )
        with jobs.database.transaction(actor) as connection:
            repository = connection.execute(
                "SELECT content_digest FROM repository_states WHERE workspace_id=%s AND id=%s",
                (actor.workspace_id, request.repository_state_id),
            ).fetchone()
            task = connection.execute(
                "SELECT c.content FROM episodes e JOIN contract_revisions c ON c.workspace_id=e.workspace_id "
                "AND c.id=e.active_contract_id WHERE e.workspace_id=%s AND e.id=%s AND e.status='running' AND c.id=%s",
                (actor.workspace_id, lease.episode_id, lease.contract_revision_id),
            ).fetchone()
            if operation.model_deployment is not None:
                registered = connection.execute(
                    "SELECT content FROM model_deployments WHERE workspace_id=%s AND content_hash=%s",
                    (actor.workspace_id, operation.model_deployment.fingerprint),
                ).fetchone()
                if (
                    registered is None
                    or registered["content"] != operation.model_deployment.to_dict()
                ):
                    raise ScopeDeniedError(
                        "The exact remote model deployment is not registered at Home"
                    )
        if (
            repository is None
            or repository["content_digest"] != operation.repository_sha256
            or task is None
            or "cog.execute:" + operation.operation_ref not in task["content"]["capabilities"]
        ):
            raise ScopeDeniedError(
                "Current task or source state no longer admits this remote operation"
            )
        if operation.model_deployment is not None:
            validate_native_request(request.value, operation.model_deployment)
        return request, operation, task["content"]

    def _grant(self, permission: str) -> WorkspaceControlGrant:
        selected = self.current_grant()
        selected.authorize(
            self.actor,
            target_workspace_id=self.target_workspace,
            permission=permission,
            expected_revision=selected.revision,
            revocation_generation=selected.revocation_generation,
            now=datetime.now(UTC),
        )
        return selected

    def eligibility(
        self, jobs: Any, actor: WorkspaceContext, lease: JobLease, *, check: Any
    ) -> tuple[dict[str, Any], dict[str, int]]:
        _request, operation, _task = check(
            "remote_profile_and_task", lambda: self._prepare(jobs, actor, lease)
        )
        grant = check("remote_direct_grant", lambda: self._grant(operation.native.permission))

        def transport() -> dict[str, Any]:
            if self.route.last_proof is None or datetime.fromisoformat(
                self.route.last_proof["expiresAt"]
            ) <= datetime.now(UTC):
                raise StateMismatchError("A fresh authenticated remote connection is required")
            self.route.carrier.exchange("status")
            self.route.observe()
            return self.route.last_proof

        observed = check("remote_native_route", transport)
        bindings = {
            "profileSha256": self.profile_hash,
            "installationSha256": operation.native.installation_sha256,
            "repositorySha256": operation.repository_sha256,
            "runtimeSha256": content_hash(
                {
                    "node": str(self.target_node),
                    "workspace": str(self.target_workspace),
                    "environment": operation.native.environment_sha256,
                }
            ),
            "nativeSha256": content_hash(
                {
                    key: observed[key]
                    for key in (
                        "operatorSha256",
                        "localNodeSha256",
                        "remoteNodeSha256",
                        "localBootId",
                        "remoteBootId",
                        "peerId",
                    )
                }
            ),
            "grantGeneration": grant.revocation_generation,
            "grantSha256": content_hash(grant.to_dict()),
            "policySha256": content_hash(grant.to_dict()),
        }
        demand = {"calls": 1, "tool_ms": operation.native.max_wall_seconds * 1000, "concurrency": 1}
        if operation.model_deployment is not None:
            demand["tokens"] = operation.model_deployment.usable_context_tokens
        return bindings, demand

    def _envelope(
        self,
        lease: JobLease,
        request: CogJobInput,
        operation: RemoteCogOperation,
        task: dict[str, Any],
        grant: WorkspaceControlGrant,
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        work = {
            "schema_version": 1,
            "operation_ref": request.operation_ref,
            "input": {"type_ref": operation.input_type_ref, "value": request.value},
            "invocation_id": str(lease.job_id),
        }
        return envelope(
            {
                "schema": "potbot.remote-effect/1",
                "effectId": str(lease.job_id),
                "jobId": str(lease.job_id),
                "agentId": str(request.agent_id),
                "leaseId": str(uuid4()),
                "sourceWorkspaceId": str(self.actor.workspace_id),
                "targetWorkspaceId": str(self.target_workspace),
                "sourceNodeId": str(self.source_node),
                "targetNodeId": str(self.target_node),
                "principalId": str(self.actor.principal_id),
                "grantId": str(grant.id),
                "grantRevision": grant.revision,
                "revocationGeneration": grant.revocation_generation,
                "grantSha256": content_hash(grant.to_dict()),
                "taskRevisionId": str(lease.contract_revision_id),
                "taskSha256": content_hash(task),
                "installationSha256": operation.native.installation_sha256,
                "environmentSha256": operation.native.environment_sha256,
                "operationId": operation.native.operation_id,
                "permission": operation.native.permission,
                "input": work,
                "inputSha256": content_hash(work),
                "issuedAt": now.isoformat(),
                "expiresAt": (now + timedelta(seconds=25)).isoformat(),
            }
        )

    def _replicate(self, grant: WorkspaceControlGrant) -> None:
        result = self.route.call("authority.update", {"grant": grant.to_dict()}).result
        if result != {"grantSha256": content_hash(grant.to_dict()), "revision": grant.revision}:
            raise StateMismatchError("Target did not acknowledge the current exact direct grant")

    def run(
        self, jobs: Any, actor: WorkspaceContext, lease: JobLease, abort: Any
    ) -> dict[str, Any]:
        request, operation, task = self._prepare(jobs, actor, lease)
        grant = self._grant(operation.native.permission)
        if abort.is_set() or jobs.cancelled(actor, lease):
            raise OperationCancelledError("Remote work was cancelled before admission")
        selected = self._envelope(lease, request, operation, task, grant)
        # Validate the complete packet before reserving or recording dispatch.
        # The existing job ledger still owns budget and terminal settlement.
        MAX_PACKET = native_client("remote_rpc").MAX_PACKET

        if len(canonical_json(selected).encode()) > MAX_PACKET - 1500:
            raise ScopeDeniedError(
                "Remote work requires an admitted artifact reference for its larger input"
            )

        def current(_connection: Any) -> dict[str, Any]:
            latest = self._grant(operation.native.permission)
            if latest.to_dict() != grant.to_dict():
                raise ScopeDeniedError("Remote control authority changed before dispatch")
            return {
                "profile": "workspace.control-grant/1",
                "grant_id": str(grant.id),
                "generation": grant.revocation_generation,
                "policy_sha256": content_hash(grant.to_dict()),
                "decision": "allow",
            }

        jobs.mark_dispatched(
            actor,
            lease,
            cog_max_wall_ms=operation.native.max_wall_seconds * 1000,
            cog_model_deployment=operation.model_deployment,
            check_cog_grant=current,
        )
        try:
            self._replicate(grant)
            result = self.route.call("effect.admit", {"effect": selected}).result
            renewed = time.monotonic()
            deadline = renewed + operation.native.max_wall_seconds + 15

            def continue_authority(*, running: bool) -> None:
                nonlocal selected, renewed
                if abort.is_set() or jobs.cancelled(actor, lease):
                    self.route.call("effect.cancel", {"effect": selected})
                    raise IndeterminateExecutionError(
                        "Remote work was cancelled after dispatch; reconcile its retained receipt"
                    )
                if time.monotonic() > deadline:
                    raise IndeterminateExecutionError("Remote work exceeded its receipt deadline")
                latest = self._grant(operation.native.permission)
                if latest.to_dict() != grant.to_dict():
                    self._replicate(latest)
                    raise IndeterminateExecutionError(
                        "Remote control authority changed after dispatch"
                    )
                if time.monotonic() - renewed >= 8:
                    _request, _operation, live_task = self._prepare(jobs, actor, lease)
                    if content_hash(live_task) != content_hash(task):
                        raise ScopeDeniedError("Home task changed after remote dispatch")
                    selected = self._envelope(lease, request, operation, task, grant)
                    if running:
                        self.route.call("effect.renew", {"effect": selected})
                    renewed = time.monotonic()

            while result["state"] in {"intent", "running"}:
                continue_authority(running=True)
                time.sleep(0.5)
                result = self.route.call("effect.status", {"effect": selected}).result
            if (
                result["effectId"] != str(lease.job_id)
                or result["state"] != "succeeded"
                or not result["outcome"]
            ):
                raise IndeterminateExecutionError(
                    "Remote effect has no successful reconciled native result"
                )
            outcome = result["outcome"]
            if type(outcome["outputBytes"]) is not int or not 0 <= outcome["outputBytes"] <= 65536:
                raise StateMismatchError("Remote output exceeds the admitted artifact bound")
            raw = bytearray()
            while len(raw) < outcome["outputBytes"]:
                # A completed effect is immutable. Refresh the read envelope
                # while retaining its exact commitment, without renewing or
                # relaunching the finished target process.
                continue_authority(running=False)
                part = self.route.call(
                    "effect.output", {"effect": selected, "offset": len(raw), "length": 2048}
                ).result
                chunk = base64.b64decode(part["data"], validate=True)
                if (
                    part["effectId"] != str(lease.job_id)
                    or part["sha256"] != outcome["outputSha256"]
                    or part["bytes"] != outcome["outputBytes"]
                    or part["offset"] != len(raw)
                    or not 0 < len(chunk) <= min(2048, outcome["outputBytes"] - len(raw))
                ):
                    raise StateMismatchError(
                        "Remote output chunk differs from its terminal receipt"
                    )
                raw.extend(chunk)
            if hashlib.sha256(raw).hexdigest() != outcome["outputSha256"]:
                raise StateMismatchError(
                    "Remote output bytes differ from their terminal commitment"
                )
            from potbot.syn_release.contracts import document

            typed = document(bytes(raw))
            if set(typed) != {"type_ref", "value"} or type_identity(
                typed["type_ref"]
            ) != type_identity(operation.output_type_ref):
                raise StateMismatchError(
                    "Remote output differs from the installed canonical result port"
                )
            metadata: dict[str, Any] = {"operation_id": str(lease.job_id)}
            if operation.model_deployment is not None:
                verified = parse_native_result(
                    bytes(raw),
                    request=request.value,
                    job_id=lease.job_id,
                    deployment=operation.model_deployment,
                )
                metadata["usage"] = {
                    "input_tokens": verified["usage"]["input_tokens"],
                    "output_tokens": verified["usage"]["output_tokens"],
                    "tokens": verified["usage"]["total_tokens"],
                }
            artifact = self.artifacts.put(actor, bytes(raw), "application/json")
            return {**metadata, "artifact_id": str(artifact["id"])}
        except (IndeterminateExecutionError, OperationCancelledError):
            raise
        except Exception:
            raise IndeterminateExecutionError(
                "Remote outcome requires reconciliation by its original job/effect identifier"
            ) from None
