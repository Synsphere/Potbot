"""Installed execution-envelope Cogs. Serialized values never select Python code."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING
from uuid import UUID

from potbot.cogs.contracts import CogSignature
from potbot.domain.serialization import canonical_json
from potbot.domain.syn import SynObject, SynRef, SynSnapshot, parse_type_ref
from potbot.semantics.embers import EmberContractBundle
from potbot.tools.execution_contracts import (
    EVENT,
    RECEIPT,
    REPLAY_REQUEST,
    REPLAY_RESULT,
    REQUEST,
    RESULT,
    SEAL_REQUEST,
    SEAL_RESULT,
    WORK_KINDS,
)

WORK_COG = "syn://type/potbot-work-cog"

if TYPE_CHECKING:
    from potbot.cogs.contracts import TypedCogValue
    from potbot.controller.execution_cogs import ExecutionCall


async def execute(
    call: ExecutionCall,
    handler: Callable[[ExecutionCall, TypedCogValue], Awaitable[TypedCogValue]],
    source: TypedCogValue,
) -> TypedCogValue:
    """Installed binding; a retained or fabricated callback has no active grant."""
    call._check()
    return await handler(call, source)


def signature(kind: str, source: str = REQUEST, target: str = RESULT) -> CogSignature:
    slug = "potbot-work-" + kind.replace("_", "-")
    return CogSignature(
        SynRef(f"syn://cog/{slug}-v1"),
        f"syn://type/{slug}-cog",
        source,
        target,
        "potbot.cogs.execution.execute",
        1,
        True,
    )


WORK_COGS = tuple(signature(kind) for kind in WORK_KINDS)
SEAL = signature("seal", SEAL_REQUEST, SEAL_RESULT)
REPLAY = signature("replay", REPLAY_REQUEST, REPLAY_RESULT)
EXECUTION_COGS = (*WORK_COGS, SEAL, REPLAY)


def execution_cog_snapshot(
    *,
    queue_transport: bool = False,
    rest_read: bool = False,
    graphql_read: bool = False,
    grpc_read: bool = False,
    python_profile: bool = False,
    pixelcue: bool = False,
    stemlab: bool = False,
    stemlab_metadata: bool = False,
    rastermoves: bool = False,
) -> SynSnapshot:
    from potbot.cogs.debugger import debugger_cog_snapshot
    from potbot.cogs.registry import _type, builtin_cog_snapshot
    from potbot.cogs.tool_contracts import contract_cog_snapshot
    from potbot.tools.execution_schemas import schemas

    base = contract_cog_snapshot()
    properties = next(
        t.properties
        for t in debugger_cog_snapshot().types
        if str(t.ref) == "syn://type/potbot-debug-tool-cog"
    )
    types = [
        *base.types,
        _type(
            WORK_COG,
            "Pinned execution Cog",
            "syn://type/cog",
            "Host-admitted work with immutable provenance",
            properties,
        ),
    ]
    wire_schemas = schemas()
    refs: tuple[str, ...] = (
        REQUEST,
        RESULT,
        SEAL_REQUEST,
        SEAL_RESULT,
        REPLAY_REQUEST,
        REPLAY_RESULT,
        RECEIPT,
    )
    if queue_transport:
        from potbot.tools.queue_transport import schemas as queue_schemas

        transport_schemas = queue_schemas()
        wire_schemas.update(transport_schemas)
        refs += tuple(transport_schemas)
    if rest_read or graphql_read or grpc_read:
        from potbot.tools.rest_cog import schemas as rest_schemas

        transport_schemas = rest_schemas(graphql=graphql_read, grpc=grpc_read)
        wire_schemas.update(transport_schemas)
        refs += tuple(transport_schemas)
    if python_profile:
        from potbot.tools.python_profile_cog import schemas as profile_schemas

        profiling = profile_schemas()
        wire_schemas.update(profiling)
        refs += tuple(profiling)
    if pixelcue:
        from potbot.tools.pixelcue_cog import schemas as pixelcue_schemas

        visual = pixelcue_schemas()
        wire_schemas.update(visual)
        refs += tuple(visual)
    if stemlab_metadata:
        from potbot.tools.stemlab_metadata_cog import schemas as metadata_schemas

        metadata = metadata_schemas()
        wire_schemas.update(metadata)
        refs += tuple(metadata)
    if stemlab:
        from potbot.tools.stemlab_cog import schemas as stemlab_schemas

        audio = stemlab_schemas()
        wire_schemas.update(audio)
        refs += tuple(audio)
    if rastermoves:
        from potbot.tools.rastermoves_cog import schemas as rastermoves_schemas

        raster = rastermoves_schemas()
        wire_schemas.update(raster)
        refs += tuple(raster)
    for ref in refs:
        types.append(
            replace(
                _type(
                    ref,
                    ref.rsplit("/", 1)[-1],
                    "synny://type/potbot-data-record",
                    "Version 1 execution envelope; observation grants no authority",
                ),
                metadata_json=canonical_json(
                    {"module": "potbot.cogs", "ontologyVersion": 1, "schema": wire_schemas[ref]}
                ),
            )
        )
    types.append(
        _type(
            EVENT,
            "Pinned work event",
            "syn://type/event",
            "Existing workspace execution ledger observation, version 1",
        )
    )
    objects = list(builtin_cog_snapshot().objects)
    for item in EXECUTION_COGS:
        types.append(
            _type(
                item.cog_type_ref,
                item.cog_ref.slug,
                WORK_COG,
                "One typed input and output with mandatory work observations",
            )
        )
        objects.append(
            SynObject(
                item.cog_ref,
                parse_type_ref(item.cog_type_ref),
                canonical_json(
                    {
                        "id": str(item.cog_ref),
                        "typeRef": item.cog_type_ref,
                        "name": item.cog_ref.slug,
                        "schemaVersion": 1,
                        "inputTypeRef": item.input_type_ref,
                        "outputTypeRef": item.output_type_ref,
                        "implementationBindingHash": item.binding_hash,
                        "handlerRef": item.handler_ref,
                        "implementationRevision": 1,
                        "requiresControllerScope": True,
                    }
                ),
            )
        )
    return replace(
        base,
        source_label=(
            "potbot-execution-rastermoves-v1"
            if rastermoves
            else "potbot-execution-stemlab-metadata-v1"
            if stemlab_metadata
            else "potbot-execution-stemlab-v1"
            if stemlab
            else "potbot-execution-pixelcue-v1"
            if pixelcue
            else "potbot-execution-queue-transport-v1"
            if queue_transport
            else "potbot-execution-rest-read-v1"
            if rest_read
            else "potbot-execution-graphql-read-v1"
            if graphql_read
            else "potbot-execution-grpc-read-v1"
            if grpc_read
            else "potbot-execution-python-profile-v1"
            if python_profile
            else "potbot-execution-provenance-v1"
        ),
        types=tuple(types),
        objects=tuple(objects),
    )


def execution_ember_bundle(
    *,
    workspace_id: UUID,
    snapshot_id: UUID,
    namespace: str,
    queue_transport: bool = False,
    rest_read: bool = False,
    graphql_read: bool = False,
    grpc_read: bool = False,
    python_profile: bool = False,
    pixelcue: bool = False,
    stemlab: bool = False,
    stemlab_metadata: bool = False,
    rastermoves: bool = False,
) -> EmberContractBundle:
    from potbot.cogs.tool_contracts import contract_ember_bundle

    return contract_ember_bundle(
        workspace_id=workspace_id,
        snapshot_id=snapshot_id,
        namespace=namespace,
        _snapshot=execution_cog_snapshot(
            queue_transport=queue_transport,
            rest_read=rest_read,
            graphql_read=graphql_read,
            grpc_read=grpc_read,
            python_profile=python_profile,
            pixelcue=pixelcue,
            stemlab=stemlab,
            stemlab_metadata=stemlab_metadata,
            rastermoves=rastermoves,
        ),
        _installed=EXECUTION_COGS,
        _cog_type=WORK_COG,
    )
