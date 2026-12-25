"""Host-owned work dispatch through pinned SYN Cogs and the shared work monitor."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from potbot.cogs.contracts import CogOutcome, CogReceipt, CogRunContext, CogSignature, TypedCogValue
from potbot.cogs.execution import EXECUTION_COGS, SEAL, WORK_COGS, execute
from potbot.controller.child_plans import (
    InstalledChildPlan,
    compile_child_plans,
    execute_child_plan,
)
from potbot.controller.cog_capability_policy import (
    CogCapabilityGrant,
    CogCapabilityPolicy,
    CogPolicyDenied,
    Denial,
)
from potbot.controller.cog_grant_store import current_cog_policy
from potbot.controller.cog_work import CogWorkMonitor, CogWorkRun
from potbot.controller.execution_journal import (
    TRANSPORT_DISPATCH_PHASE,
    TRANSPORT_EFFECT_KINDS,
    PinnedExecutionJournal,
)
from potbot.domain.errors import (
    IndeterminateExecutionError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.serialization import canonical_json
from potbot.tools.execution_contracts import EVENT, WORK_KINDS, ExecutionPolicy, WorkBinding, fields
from potbot.tools.python_profile_worker import OPERATION as PROFILE_OPERATION
from potbot.tools.sandbox_cog_worker import (
    SandboxedCogExecutor,
    SandboxedCogOperation,
    require_isolated_work,
)
from potbot.tools.semantic_contracts import ToolSemanticCatalog

if TYPE_CHECKING:
    from potbot.tools.api_grpc import InstalledGrpcRead
    from potbot.tools.api_https import InstalledGraphqlRead, InstalledRestRead


@dataclass(frozen=True, slots=True)
class HostOperation:
    """Trusted controller service only (artifact/receipt control plane).

    Forbidden as an executable work installation in ExecutionCogRuntime.
    Arbitrary execution must use a SandboxedCogOperation, not a Python callback.
    """

    binding: WorkBinding
    handler: Callable[[ExecutionCall, TypedCogValue], Awaitable[TypedCogValue]]

    def __post_init__(self) -> None:
        if not callable(self.handler) or self.binding.kind not in WORK_KINDS:
            raise ScopeDeniedError("Work requires an installed host handler")
        if self.binding.parent_event_id or self.binding.links:
            raise ScopeDeniedError("Causation belongs to an invocation, not an installation")


class ExecutionCall:
    """Trusted callback context; child work returns through the same Cog boundary."""

    def __init__(
        self,
        runtime: ExecutionCogRuntime,
        work: CogWorkRun,
        depth: int,
        capability_grant: CogCapabilityGrant | None = None,
        grant_generation: int | None = None,
    ) -> None:
        self.runtime, self.work, self.depth = runtime, work, depth
        self.owner = asyncio.current_task()
        self.capability_grant = capability_grant
        self.grant_generation = grant_generation

    def _check(self) -> None:
        if (
            self.work.terminal
            or asyncio.current_task() is not self.owner
            or self.runtime._live.get(self.work.context.invocation_id) is not self
        ):
            raise ScopeDeniedError("Work callbacks are confined to their admitted live task")

    def progress(self, phase: str) -> None:
        self._check()
        if (
            not isinstance(phase, str)
            or not 1 <= len(phase) <= 64
            or any(ord(c) < 33 for c in phase)
        ):
            raise InvalidInputError("Progress phase must be a bounded identifier")
        self.work.progress(phase)

    async def child(
        self, kind: str, operation_ref: str, value: TypedCogValue, *, links: tuple[UUID, ...] = ()
    ) -> CogOutcome:
        self._check()
        if self.depth >= 16 or len(self.work.child_runs) >= 32 or kind not in WORK_KINDS:
            raise ScopeDeniedError("Nested work exceeds its bounded installed scope")
        signature = WORK_COGS[WORK_KINDS.index(kind)]
        source = TypedCogValue(
            signature.input_type_ref,
            {
                "schema_version": 1,
                "operation_ref": operation_ref,
                "input": {"type_ref": value.type_ref, "value": value.value},
            },
        )
        return await self._child(signature, source, links)

    async def child_cog(
        self, cog_ref: str, source: TypedCogValue, *, links: tuple[UUID, ...] = ()
    ) -> CogOutcome:
        """Invoke a fixed installed tool through the same parent/admission boundary."""
        self._check()
        signature = next(
            (s for s in self.runtime._direct_operations if str(s.cog_ref) == cog_ref), None
        )
        if signature is None:
            raise ScopeDeniedError("Child Cog is not installed in this host profile")
        return await self._child(signature, source, links)

    async def _child(
        self, signature: CogSignature, source: TypedCogValue, links: tuple[UUID, ...]
    ) -> CogOutcome:
        self._check()
        if self.depth >= 16 or len(self.work.child_runs) >= 32:
            raise ScopeDeniedError("Nested work exceeds its bounded installed scope")
        self.progress("child_dispatch")
        assert self.work.previous is not None
        context = replace(self.work.context, invocation_id=uuid4(), upstream_receipt_hash=None)
        outcome = await self.runtime._invoke(
            signature,
            source,
            context,
            parent_event_id=UUID(self.work.previous["id"]),
            links=links,
            depth=self.depth + 1,
            parent_grant=self.capability_grant,
            parent_grant_generation=self.grant_generation,
        )
        self.work.child_runs.append(
            {
                "run_id": str(context.invocation_id),
                "status": "completed",
                "receipt_hash": outcome.receipt.fingerprint,
            }
        )
        self.progress("child_completed")
        return outcome


class ExecutionCogRuntime:
    def __init__(
        self,
        *,
        database: Any,
        artifacts: Any,
        actor: Any,
        snapshot_id: UUID,
        task_revision_id: UUID,
        repository_state_id: UUID,
        emitter_run_id: UUID,
        policy: ExecutionPolicy,
        operations: tuple[SandboxedCogOperation, ...],
        admit: Callable[[CogSignature, TypedCogValue, CogRunContext], None],
        receipts: Any = None,
        artifact_ranges: Any = None,
        artifact_uploads: Any = None,
        browser_service: Any = None,
        sandbox_executor: SandboxedCogExecutor | None = None,
        sandbox_agent_id: UUID | None = None,
        child_plans: tuple[InstalledChildPlan, ...] = (),
        admit_transport_recovery: Callable[[UUID], None] | None = None,
        rest_read: InstalledRestRead | None = None,
        graphql_read: InstalledGraphqlRead | None = None,
        grpc_read: InstalledGrpcRead | None = None,
        capability_policy: CogCapabilityPolicy | None = None,
        persistent_cog_grants: bool = False,
    ) -> None:
        from potbot.cogs.execution import execution_ember_bundle
        from potbot.cogs.registry import BoundCogRegistry
        from potbot.domain.syn import SynSnapshot
        from potbot.semantics.ember_service import EmberContractService
        from potbot.semantics.service import SynService
        from potbot.tools.queue_transport import queue_target
        from potbot.tools.queue_transport_worker import REQUEST as QUEUE_REQUEST
        from potbot.tools.repository import RepositoryStateStore

        if not callable(admit) or not isinstance(operations, tuple) or len(operations) > 128:
            raise ScopeDeniedError(
                "Execution needs independent host admission and bounded installations"
            )
        # The only installed *worker* implementation is an admitted sandbox
        # executable. Legacy HostOperation callbacks cannot dispatch model work.
        require_isolated_work(operations)
        from potbot.tools.pixelcue_cog import require_pixelcue
        from potbot.tools.pixelcue_worker import OPERATION as PIXELCUE_OPERATION
        from potbot.tools.pixelcue_worker import REQUEST as PIXELCUE_REQUEST
        from potbot.tools.pixelcue_worker import RESULT as PIXELCUE_RESULT
        from potbot.tools.python_profile_cog import require_python_profile
        from potbot.tools.python_profile_worker import REQUEST as PROFILE_REQUEST
        from potbot.tools.rastermoves_cog import require_rastermoves
        from potbot.tools.rastermoves_worker import OPERATION as RASTERMOVES_OPERATION
        from potbot.tools.rastermoves_worker import REQUEST as RASTERMOVES_REQUEST
        from potbot.tools.rastermoves_worker import RESULT as RASTERMOVES_RESULT
        from potbot.tools.stemlab_cog import require_stemlab
        from potbot.tools.stemlab_worker import OPERATION as STEMLAB_OPERATION
        from potbot.tools.stemlab_worker import REQUEST as STEMLAB_REQUEST
        from potbot.tools.stemlab_worker import RESULT as STEMLAB_RESULT

        pixelcue_operations = tuple(
            op
            for op in operations
            if op.binding.operation_ref == PIXELCUE_OPERATION
            or op.binding.input_type_ref == PIXELCUE_REQUEST
            or op.binding.output_type_ref == PIXELCUE_RESULT
        )
        if pixelcue_operations:
            if len(operations) != 1 or any(
                item is not None
                for item in (
                    artifact_ranges,
                    artifact_uploads,
                    browser_service,
                    receipts,
                    rest_read,
                    graphql_read,
                    grpc_read,
                )
            ):
                raise ScopeDeniedError("PixelCue requires its dedicated sealed profile")
            require_pixelcue(pixelcue_operations[0])
        from potbot.tools import stemlab_metadata_worker
        from potbot.tools.stemlab_metadata_cog import require_metadata

        metadata_operations = tuple(
            op
            for op in operations
            if op.argv[0] == stemlab_metadata_worker.EXECUTABLE
            or op.binding.operation_ref == stemlab_metadata_worker.OPERATION
            or op.binding.input_type_ref == stemlab_metadata_worker.REQUEST
            or op.binding.output_type_ref == stemlab_metadata_worker.RESULT
        )
        if metadata_operations:
            if len(operations) != 1 or any(
                item is not None
                for item in (
                    artifact_ranges,
                    artifact_uploads,
                    browser_service,
                    receipts,
                    rest_read,
                    graphql_read,
                    grpc_read,
                )
            ):
                raise ScopeDeniedError("StemLab metadata requires its dedicated sealed profile")
            require_metadata(metadata_operations[0])
        stemlab_operations = tuple(
            op
            for op in operations
            if op.binding.operation_ref == STEMLAB_OPERATION
            or op.binding.input_type_ref == STEMLAB_REQUEST
            or op.binding.output_type_ref == STEMLAB_RESULT
        )
        if stemlab_operations:
            if len(operations) != 1 or any(
                item is not None
                for item in (
                    artifact_ranges,
                    artifact_uploads,
                    browser_service,
                    receipts,
                    rest_read,
                    graphql_read,
                    grpc_read,
                )
            ):
                raise ScopeDeniedError("StemLab requires its dedicated sealed profile")
            require_stemlab(stemlab_operations[0])
        rastermoves_operations = tuple(
            op
            for op in operations
            if op.binding.operation_ref == RASTERMOVES_OPERATION
            or op.binding.input_type_ref == RASTERMOVES_REQUEST
            or op.binding.output_type_ref == RASTERMOVES_RESULT
        )
        if rastermoves_operations:
            if len(operations) != 1 or any(
                item is not None
                for item in (
                    artifact_ranges,
                    artifact_uploads,
                    browser_service,
                    receipts,
                    rest_read,
                    graphql_read,
                    grpc_read,
                )
            ):
                raise ScopeDeniedError("RasterMoves requires its dedicated sealed profile")
            require_rastermoves(rastermoves_operations[0])
        profile_operations = tuple(
            op
            for op in operations
            if op.binding.operation_ref == PROFILE_OPERATION
            or op.binding.input_type_ref == PROFILE_REQUEST
        )
        if profile_operations:
            if len(operations) != 1 or any(
                x is not None for x in (artifact_ranges, browser_service, receipts)
            ):
                raise ScopeDeniedError("Python profiling requires its dedicated sealed profile")
            require_python_profile(profile_operations[0])
        queue_operations = tuple(
            op for op in operations if op.binding.input_type_ref == QUEUE_REQUEST
        )
        for op in queue_operations:
            queue_target(op)
        if queue_operations and (
            len(operations) != 1 or artifact_ranges is not None or browser_service is not None
        ):
            raise ScopeDeniedError("Queue requires a dedicated installed transport profile")
        rest_ops = tuple(op for op in operations if op.directed_rest)
        graphql_ops = tuple(op for op in operations if op.directed_graphql)
        grpc_ops = tuple(op for op in operations if op.directed_grpc)
        if (
            bool(rest_ops) != (rest_read is not None)
            or bool(graphql_ops) != (graphql_read is not None)
            or bool(grpc_ops) != (grpc_read is not None)
            or (
                (rest_ops or graphql_ops or grpc_ops)
                and (
                    len(operations) != 1
                    or artifact_ranges is not None
                    or browser_service is not None
                    or receipts is not None
                )
            )
        ):
            raise ScopeDeniedError("API read requires a dedicated installed transport profile")
        if rest_read is not None:
            from potbot.tools.api_https import InstalledRestRead
            from potbot.tools.rest_cog import require_rest_cog

            if not isinstance(rest_read, InstalledRestRead) or rest_read.actor != actor:
                raise ScopeDeniedError("REST installation belongs to another principal")
            require_rest_cog(rest_read, rest_ops[0])
        if graphql_read is not None:
            from potbot.tools.api_https import InstalledGraphqlRead
            from potbot.tools.rest_cog import require_graphql_cog

            if not isinstance(graphql_read, InstalledGraphqlRead) or graphql_read.actor != actor:
                raise ScopeDeniedError("GraphQL installation belongs to another principal")
            require_graphql_cog(graphql_read, graphql_ops[0])
        if grpc_read is not None:
            from potbot.tools.api_grpc import InstalledGrpcRead
            from potbot.tools.rest_cog import require_grpc_cog

            if not isinstance(grpc_read, InstalledGrpcRead) or grpc_read.actor != actor:
                raise ScopeDeniedError("gRPC installation belongs to another principal")
            require_grpc_cog(grpc_read, grpc_ops[0])
        self.rest_read = rest_read
        self.graphql_read = graphql_read
        self.grpc_read = grpc_read
        self.admit_transport_recovery = admit_transport_recovery
        if operations and (
            not isinstance(sandbox_executor, SandboxedCogExecutor)
            or not isinstance(sandbox_agent_id, UUID)
        ):
            raise ScopeDeniedError(
                "Cog worker requires a qualified sandbox executor and registered agent"
            )
        self.sandbox_executor, self.sandbox_agent_id = sandbox_executor, sandbox_agent_id
        if capability_policy is not None and (
            type(capability_policy) is not CogCapabilityPolicy
            or capability_policy.actor != actor
            or capability_policy.agent_id != sandbox_agent_id
            or capability_policy.revision_sha256 != policy.policy_revision_hash
            or not operations
        ):
            raise ScopeDeniedError(
                "Cog capability policy differs from the installed controller scope"
            )
        self.capability_policy = capability_policy
        if type(persistent_cog_grants) is not bool or (
            persistent_cog_grants and (capability_policy is not None or not operations)
        ):
            raise ScopeDeniedError(
                "Persistent Cog grants require their own installed controller profile"
            )
        self.persistent_cog_grants = persistent_cog_grants
        if browser_service is not None and (
            artifact_ranges is not None or artifact_uploads is not None
        ):
            raise ScopeDeniedError("Browser and artifact profiles need distinct sealed catalogues")
        if artifact_uploads is not None and artifact_ranges is None:
            raise ScopeDeniedError("Upload profile requires its matching range service")
        if artifact_ranges is not None:
            from potbot.cogs.artifact_ranges import (
                artifact_range_ember_bundle,
                installed_operations,
            )
            from potbot.controller.artifact_ranges import ArtifactRangeService

            if (
                not isinstance(artifact_ranges, ArtifactRangeService)
                or artifact_ranges.actor != actor
                or artifact_ranges.policy != policy
                or artifact_ranges.db is not database
                or artifact_ranges.artifacts is not artifacts
            ):
                raise ScopeDeniedError("Artifact service belongs to another host scope")
            self.registry = BoundCogRegistry.artifact_ranges()
            ember_bundle = artifact_range_ember_bundle
            self._direct_operations = installed_operations(artifact_ranges, policy)
            if artifact_uploads is not None:
                from potbot.cogs.artifact_uploads import artifact_upload_ember_bundle
                from potbot.cogs.artifact_uploads import installed_operations as upload_operations
                from potbot.controller.artifact_uploads import ArtifactUploadService

                if (
                    not isinstance(artifact_uploads, ArtifactUploadService)
                    or artifact_uploads.actor != actor
                    or artifact_uploads.policy != policy
                    or artifact_uploads.db is not database
                    or artifact_uploads.artifacts is not artifacts
                ):
                    raise ScopeDeniedError("Upload service belongs to another host scope")
                self.registry = BoundCogRegistry.artifact_uploads()
                ember_bundle = artifact_upload_ember_bundle
                self._direct_operations.update(upload_operations(artifact_uploads, policy))
        elif browser_service is not None:
            from potbot.cogs.browser import browser_ember_bundle
            from potbot.cogs.browser import installed_operations as browser_operations
            from potbot.controller.browser_cogs import BrowserControlService

            if (
                not isinstance(browser_service, BrowserControlService)
                or browser_service.actor != actor
                or browser_service.policy != policy
                or browser_service.artifacts is not artifacts
            ):
                raise ScopeDeniedError("browser service differs from the pinned controller scope")
            self.registry = BoundCogRegistry.browser()
            ember_bundle = browser_ember_bundle
            self._direct_operations = browser_operations(browser_service, policy)
        else:
            self.registry = BoundCogRegistry.provenance(
                queue_transport=bool(queue_operations),
                rest_read=bool(rest_ops),
                graphql_read=bool(graphql_ops),
                grpc_read=bool(grpc_ops),
                python_profile=bool(profile_operations),
                pixelcue=bool(pixelcue_operations),
                stemlab=bool(stemlab_operations),
                stemlab_metadata=bool(metadata_operations),
                rastermoves=bool(rastermoves_operations),
            )
            from functools import partial

            ember_bundle = partial(
                execution_ember_bundle,
                queue_transport=bool(queue_operations),
                rest_read=bool(rest_ops),
                graphql_read=bool(graphql_ops),
                grpc_read=bool(grpc_ops),
                python_profile=bool(profile_operations),
                pixelcue=bool(pixelcue_operations),
                stemlab=bool(stemlab_operations),
                stemlab_metadata=bool(metadata_operations),
                rastermoves=bool(rastermoves_operations),
            )
            self._direct_operations = {}
        with database.transaction(actor) as connection:
            sealed = SynService._snapshot(connection, actor, snapshot_id)
        imported = SynSnapshot.from_dict(
            json.loads(artifacts.read(actor, sealed["artifact_id"]))["source"]
        )
        state = RepositoryStateStore(database, artifacts).get(actor, repository_state_id)
        if profile_operations:
            _, filename, source_sha, _ = profile_operations[0].argv
            if not any(
                entry["path"] == filename and entry["sha256"] == source_sha
                for entry in state["manifest"]["files"]
            ):
                raise ScopeDeniedError("Profiling source is outside the pinned repository state")
        if (
            imported.fingerprint != self.registry.snapshot.fingerprint
            or sealed["source_hash"] != imported.fingerprint
            or state["content_digest"] != policy.source_digest
        ):
            raise ScopeDeniedError(
                "Execution requires its exact sealed catalog and repository revision"
            )
        EmberContractService(database).import_bundle(
            actor,
            snapshot_id,
            ember_bundle(
                workspace_id=actor.workspace_id,
                snapshot_id=snapshot_id,
                namespace=sealed["namespace"],
            ),
        )
        self.db, self.artifacts, self.actor, self.snapshot_id = (
            database,
            artifacts,
            actor,
            snapshot_id,
        )
        self.task_revision, self.repository_state, self.emitter = (
            task_revision_id,
            repository_state_id,
            emitter_run_id,
        )
        self.policy, self.admit, self.receipts = policy, admit, receipts
        if receipts is not None and (receipts.actor != actor or receipts.policy != policy):
            raise ScopeDeniedError("Receipt service belongs to another actor or policy revision")
        self.catalog = ToolSemanticCatalog(imported)
        self.operations = {(op.binding.kind, op.binding.operation_ref): op for op in operations}
        if len(self.operations) != len(operations) or any(
            op.binding.policy != policy for op in operations
        ):
            raise ScopeDeniedError("Duplicate or differently pinned host installations")
        self.child_plans = compile_child_plans(operations, child_plans)
        for installed in operations:
            self.catalog.schema_hash(installed.binding.input_type_ref)
            self.catalog.schema_hash(installed.binding.output_type_ref)
        for direct in self._direct_operations.values():
            self.catalog.schema_hash(direct.binding.input_type_ref)
            self.catalog.schema_hash(direct.binding.output_type_ref)
        if operations:
            # Bind the ordinary execution path, not an opt-in helper left to callers.
            assert self.sandbox_executor is not None
            self.sandbox_executor.bind_context(database, actor, operations)
        self.browser_service = browser_service
        self._seen: set[UUID] = set()
        self._live: dict[UUID, ExecutionCall] = {}
        self._poisoned = False

    def _admission(
        self, signature: CogSignature, source: TypedCogValue, context: CogRunContext
    ) -> None:
        checked = TypedCogValue(
            source.type_ref, json.loads(canonical_json(source.value)), source.source_artifact_id
        )
        self.admit(signature, checked, context)
        if checked.fingerprint != source.fingerprint:
            raise StateMismatchError("Admission changed the supplied work input")
        if self.sandbox_executor is not None and self.sandbox_agent_id is not None:
            self.sandbox_executor.syn_probe(self.actor, self.sandbox_agent_id)

    async def invoke(
        self, signature: CogSignature, source: TypedCogValue, context: CogRunContext
    ) -> CogOutcome:
        return await self._invoke(signature, source, context)

    def recover_rest_read(self, run_id: UUID) -> dict[str, Any]:
        from potbot.controller.rest_read import recover_rest_read

        return recover_rest_read(self.db, self.artifacts, self.actor, run_id)

    def recover_graphql_read(self, run_id: UUID) -> dict[str, Any]:
        from potbot.controller.rest_read import recover_graphql_read

        return recover_graphql_read(self.db, self.artifacts, self.actor, run_id)

    def recover_grpc_read(self, run_id: UUID) -> dict[str, Any]:
        from potbot.controller.rest_read import recover_grpc_read

        return recover_grpc_read(self.db, self.artifacts, self.actor, run_id)

    async def reconcile_transport_effect(self, run_id: UUID) -> dict[str, Any]:
        from potbot.controller.sandbox_transport import reconcile_queue_effect

        return await reconcile_queue_effect(self, run_id)

    async def _invoke(
        self,
        signature: CogSignature,
        source: TypedCogValue,
        context: CogRunContext,
        *,
        parent_event_id: UUID | None = None,
        links: tuple[UUID, ...] = (),
        depth: int = 0,
        parent_grant: CogCapabilityGrant | None = None,
        parent_grant_generation: int | None = None,
    ) -> CogOutcome:
        if (
            signature not in (*EXECUTION_COGS, *self._direct_operations)
            or (self._poisoned and signature in (*WORK_COGS, *self._direct_operations))
            or context.cog_snapshot_hash != self.registry.snapshot.fingerprint
            or context.task_revision_id != self.task_revision
            or context.repository_state_id != self.repository_state
            or context.invocation_id in self._seen
            or len(self._seen) >= 4096
            or source.type_ref != signature.input_type_ref
        ):
            raise ScopeDeniedError("Execution differs from the admitted one-use Cog scope")
        source = TypedCogValue(
            source.type_ref, json.loads(canonical_json(source.value)), source.source_artifact_id
        )
        self.catalog.validate(source)
        op: SandboxedCogOperation | HostOperation | None = None
        if signature in WORK_COGS:
            request = fields(source.value, {"schema_version", "operation_ref", "input"})
            kind = WORK_KINDS[WORK_COGS.index(signature)]
            if not isinstance(request["operation_ref"], str):
                raise InvalidInputError("Operation requires its installed native identity")
            op = self.operations.get((kind, request["operation_ref"]))
            if op is None:
                raise ScopeDeniedError("No host installation for this kind and operation")
            payload = request["input"]
            if (
                not isinstance(payload, dict)
                or set(payload) != {"type_ref", "value"}
                or payload["type_ref"] != op.binding.input_type_ref
            ):
                raise InvalidInputError("Work input differs from the installed semantic port")
            typed = TypedCogValue(payload["type_ref"], json.loads(canonical_json(payload["value"])))
            typed_hash = typed.fingerprint
            self.catalog.validate(typed)
            binding = replace(op.binding, parent_event_id=parent_event_id, links=links)
        elif signature in self._direct_operations:
            op = self._direct_operations[signature]
            kind, typed, typed_hash = op.binding.kind, source, source.fingerprint
            binding = replace(op.binding, parent_event_id=parent_event_id, links=links)
        else:
            if self.receipts is None or parent_event_id is not None:
                raise ScopeDeniedError(
                    "Receipt Cogs need their host-owned service and independent root"
                )
            kind = "seal" if signature == SEAL else "replay"
            binding = WorkBinding(
                kind,
                f"syn://thing/potbot-work-{kind}-v1",
                signature.input_type_ref,
                signature.output_type_ref,
                signature.binding_hash,
                "read_only",
                self.policy,
            )
        transport_effect = (
            isinstance(op, SandboxedCogOperation)
            and kind in TRANSPORT_EFFECT_KINDS
            and binding.effect_class != "read_only"
        )
        from potbot.controller.sandbox_transport import QueueEffect
        from potbot.tools.queue_transport_worker import REQUEST as QUEUE_REQUEST

        queue_effect = None
        if isinstance(op, SandboxedCogOperation) and op.binding.input_type_ref == QUEUE_REQUEST:
            assert self.sandbox_agent_id is not None
            queue_effect = QueueEffect.installed(op, typed.value, self.sandbox_agent_id)
        capability_policy = (
            self.capability_policy if isinstance(op, SandboxedCogOperation) else None
        )
        persistent_grants = isinstance(op, SandboxedCogOperation) and self.persistent_cog_grants
        capability_grant: CogCapabilityGrant | None = None
        grant_generation: int | None = None

        def check_capability(connection: Any) -> None:
            if capability_policy is not None:
                assert capability_grant is not None
                if persistent_grants:
                    assert self.sandbox_agent_id is not None and grant_generation is not None
                    current = current_cog_policy(
                        connection, self.actor, self.sandbox_agent_id, for_dispatch=True
                    )
                    if current is None or current.generation != grant_generation:
                        raise CogPolicyDenied(Denial.REPLACED)
                capability_policy.require_active_task(connection, context, capability_grant)

        read_attempt = None
        if isinstance(op, SandboxedCogOperation) and (
            op.directed_rest or op.directed_graphql or op.directed_grpc
        ):
            from potbot.controller.rest_read import ApiReadAttempt

            read = (
                self.grpc_read
                if op.directed_grpc
                else (self.graphql_read if op.directed_graphql else self.rest_read)
            )
            assert read is not None
            read_attempt = ApiReadAttempt(
                self.db,
                self.artifacts,
                self.actor,
                read,
                typed,
                context,
                check_policy=check_capability
                if capability_policy is not None or persistent_grants
                else None,
            )
        journal = PinnedExecutionJournal(
            self.db,
            self.artifacts,
            self.actor,
            snapshot_id=self.snapshot_id,
            signature=signature,
            source=source,
            context=context,
            binding=binding,
            emitter=self.emitter,
            isolated_transport_effect=transport_effect,
            queue_effect=queue_effect,
        )
        monitor = CogWorkMonitor(
            journal, self.artifacts, self.actor, emitter_run_id=self.emitter, event_type_ref=EVENT
        )
        original_hash = source.fingerprint
        self._seen.add(context.invocation_id)
        try:
            if persistent_grants:
                assert self.sandbox_agent_id is not None
                with self.db.transaction(self.actor) as connection:
                    published = current_cog_policy(connection, self.actor, self.sandbox_agent_id)
                if published is None:
                    raise CogPolicyDenied(Denial.INSTALLATION)
                capability_policy = published.policy
                grant_generation = published.generation
                if parent_event_id is not None and grant_generation != parent_grant_generation:
                    raise CogPolicyDenied(Denial.REPLACED)
            if capability_policy is not None:
                assert self.sandbox_executor is not None and self.sandbox_agent_id is not None
                assert isinstance(op, SandboxedCogOperation)
                if parent_event_id is not None and parent_grant is None:
                    raise CogPolicyDenied(Denial.PARENT)
                native = self.sandbox_executor.syn_provenance(self.actor, self.sandbox_agent_id)
                capability_grant = capability_policy.select(
                    self.actor,
                    self.sandbox_agent_id,
                    native,
                    op,
                    parent=parent_grant,
                )
                with self.db.transaction(self.actor) as connection:
                    check_capability(connection)
            self._admission(signature, source, context)
        except ScopeDeniedError as error:
            try:
                if isinstance(error, CogPolicyDenied):
                    monitor.denied(signature, source, context, reason=error.reason.value)
                else:
                    monitor.denied(signature, source, context)
            except Exception:
                self._poisoned = True
                raise
            raise
        if source.fingerprint != original_hash:
            raise StateMismatchError("Admission changed the frozen work input")
        try:
            implementation = binding.to_dict()
            if self.sandbox_executor is not None and self.sandbox_agent_id is not None:
                native_binding = self.sandbox_executor.syn_provenance(
                    self.actor, self.sandbox_agent_id
                )
                if native_binding is not None:
                    implementation["syn_native"] = native_binding
            if capability_policy is not None and capability_grant is not None:
                implementation["capability_policy"] = {
                    "sha256": capability_policy.fingerprint,
                    "capabilities": sorted(
                        capability.value for capability in capability_grant.capabilities
                    ),
                    "decision": "allow",
                }
                if grant_generation is not None:
                    implementation["capability_policy"]["generation"] = grant_generation
            work = monitor.begin(signature, source, context, implementation=implementation)
        except Exception:
            self._poisoned = True
            raise
        dispatched = False
        try:
            work.progress("admitted_dispatch")
            self._admission(signature, source, context)
            if source.fingerprint != original_hash:
                raise StateMismatchError("Work input changed before dispatch")
            dispatched = not transport_effect
            call = ExecutionCall(self, work, depth, capability_grant, grant_generation)
            if op:
                # The timeout task owns callbacks; no detached task inherits its grant.
                async def run() -> TypedCogValue:
                    nonlocal dispatched
                    call.owner = asyncio.current_task()
                    self._live[context.invocation_id] = call
                    try:
                        if isinstance(op, SandboxedCogOperation):
                            if self.sandbox_executor is None or self.sandbox_agent_id is None:
                                raise ScopeDeniedError("Cog worker has no host-authorized sandbox")
                            if capability_policy is not None:
                                native = self.sandbox_executor.syn_provenance(
                                    self.actor, self.sandbox_agent_id
                                )
                                capability_policy.select(
                                    self.actor,
                                    self.sandbox_agent_id,
                                    native,
                                    op,
                                    parent=parent_grant,
                                )
                                with self.db.transaction(self.actor) as connection:
                                    check_capability(connection)
                            if not transport_effect:
                                call.progress("sandbox_worker_dispatched")
                            syn_grant = self.sandbox_executor.authorize_syn(
                                op, typed, context, self.actor, self.sandbox_agent_id
                            )
                            if transport_effect:
                                # Write-ahead evidence must commit before calling
                                # the only authorized worker executor. A storage
                                # failure never falls back to a host transport.
                                dispatched = True
                                call.progress(TRANSPORT_DISPATCH_PHASE)
                            response = await self.sandbox_executor.execute(
                                op,
                                typed,
                                context,
                                self.actor,
                                self.sandbox_agent_id,
                                syn_authorization=syn_grant,
                                **(
                                    {"api_read": read_attempt.execute}
                                    if read_attempt is not None
                                    else {}
                                ),
                            )
                            # Validate the parent result before authorizing *any*
                            # planned child effect. A malformed guest response
                            # must never fan out into independently admitted work.
                            if (
                                not isinstance(response, TypedCogValue)
                                or response.type_ref != op.binding.output_type_ref
                                or typed.fingerprint != typed_hash
                            ):
                                raise StateMismatchError(
                                    "Parent sandbox result is not the pinned typed port"
                                )
                            self.catalog.validate(response)
                            if op.binding.operation_ref == PROFILE_OPERATION:
                                _, _, source_sha, python_sha = op.argv
                                if (
                                    response.value["source_sha256"] != source_sha
                                    or response.value["interpreter_sha256"] != python_sha
                                    or response.value["repetitions"] != typed.value["repetitions"]
                                ):
                                    raise StateMismatchError(
                                        "Profiling result differs from the installed input pins"
                                    )
                            if (
                                len(canonical_json(response.value).encode("utf-8"))
                                > self.policy.max_output_bytes
                            ):
                                raise InvalidInputError("Parent output exceeds inline policy bound")
                            plan = self.child_plans.get((op.binding.kind, op.binding.operation_ref))
                            if plan is not None:
                                await execute_child_plan(call, typed, plan)
                            return response
                        # Only independently constructed trusted controller
                        # artifact services may remain in this process.
                        if signature not in self._direct_operations or not isinstance(
                            op, HostOperation
                        ):
                            raise ScopeDeniedError("in-process Cog worker handler rejected")
                        return await execute(call, op.handler, typed)
                    finally:
                        self._live.pop(context.invocation_id, None)

                budget_s = self.policy.max_wall_ms / 1000
                # The child has its own hard wall deadline. Allow its supervisor
                # time to confirm process-tree shutdown and forensic audit.
                result = await asyncio.wait_for(
                    run(), timeout=budget_s + (10 if isinstance(op, SandboxedCogOperation) else 0)
                )
                if typed.fingerprint != typed_hash:
                    raise StateMismatchError("Handler mutated its pinned semantic input")
                if (
                    not isinstance(result, TypedCogValue)
                    or result.type_ref != op.binding.output_type_ref
                ):
                    raise StateMismatchError("Handler returned a different semantic port")
                self.catalog.validate(result)
                value = (
                    result.value
                    if signature in self._direct_operations
                    else {
                        "schema_version": 1,
                        "operation_ref": op.binding.operation_ref,
                        "result": {"type_ref": result.type_ref, "value": result.value},
                        "work_run_id": str(context.invocation_id),
                        "status": "completed",
                    }
                )
            else:

                async def inspect(call: ExecutionCall, request: TypedCogValue) -> TypedCogValue:
                    call.progress("receipt_inspection")
                    value = (
                        self.receipts.seal(request.value)
                        if signature == SEAL
                        else self.receipts.replay(request.value)
                    )
                    return TypedCogValue(signature.output_type_ref, value)

                self._live[context.invocation_id] = call
                try:
                    value = (await execute(call, inspect, source)).value
                finally:
                    self._live.pop(context.invocation_id, None)
            if len(canonical_json(value).encode("utf-8")) > self.policy.max_output_bytes:
                raise InvalidInputError("Inline work output exceeds the admitted byte limit")
            work.progress("typed_result_validated")
            output = TypedCogValue(signature.output_type_ref, value)
            self.catalog.validate(output)
            receipt = CogReceipt(
                str(signature.cog_ref),
                signature.cog_type_ref,
                signature.binding_hash,
                context.cog_snapshot_hash,
                context.task_revision_id,
                context.repository_state_id,
                context.invocation_id,
                source.type_ref,
                source.fingerprint,
                output.type_ref,
                output.fingerprint,
                UUID(str(work.input["id"])),
                context.upstream_receipt_hash,
                journal.scope_hash,
            )
            outcome = CogOutcome(output, receipt)
            work.complete(outcome)
            return outcome
        except BaseException as error:
            # An interrupted sandbox process can outlive its controller task.
            # Even a nominal read-only Cog needs operator reconciliation when
            # its process tree/audit is indeterminate; never emit a clean retry.
            uncertain = dispatched and (
                binding.effect_class != "read_only"
                or (
                    isinstance(op, SandboxedCogOperation)
                    and isinstance(error, (IndeterminateExecutionError, asyncio.CancelledError))
                )
            )
            self._poisoned |= uncertain
            if (
                uncertain
                and binding.kind == "browser"
                and signature in self._direct_operations
                and self.browser_service is not None
            ):
                # The command can succeed before post-admission, result
                # validation or durable completion fails. Poisoning just this
                # runtime would leave its browser open to another caller.
                # Only the service's admitted invocation map selects a session.
                try:
                    self.browser_service.fence_invocation(context.invocation_id)
                except Exception:
                    # Preserve the original failure and durable indeterminate
                    # status; never imply that process shutdown was confirmed.
                    pass
            try:
                if not work.terminal:
                    work.fail(
                        uncertain=uncertain,
                        cancelled=isinstance(error, asyncio.CancelledError) and not uncertain,
                        reason=error.reason.value
                        if isinstance(error, CogPolicyDenied)
                        else type(error).__name__,
                    )
            except Exception:
                self._poisoned = True
                raise IndeterminateExecutionError(
                    "Work monitoring failed; reconcile the durable invocation"
                ) from error
            raise
