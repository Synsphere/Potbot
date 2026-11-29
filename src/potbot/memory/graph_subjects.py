"""Resolve memory graph identity against an admitted Syn snapshot occurrence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid5

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.syn import SynnyRef, SynRef, parse_ref, type_identity

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext


@dataclass(frozen=True, slots=True)
class SealedGraphSubject:
    workspace_id: UUID
    namespace_id: UUID
    repository_id: UUID
    snapshot_id: UUID
    source_id: UUID
    source_ref: SynRef | SynnyRef

    @property
    def owner_ref(self) -> str:
        if self.source_ref.kind == "type":
            return f"syn://type/{type_identity(self.source_ref)}"
        return str(self.source_ref)

    @property
    def graph_id(self) -> UUID:
        # Keep the IDs already persisted by workflow-memory admission.
        return uuid5(self.workspace_id, f"object-memory:{self.namespace_id}:{self.owner_ref}")

    @property
    def source_type_ref(self) -> str | None:
        return str(self.source_ref) if self.source_ref.kind == "type" else None

    @property
    def source_object_ref(self) -> str | None:
        return str(self.source_ref) if self.source_ref.kind != "type" else None


def resolve_sealed_graph_subject(
    connection: Any, actor: WorkspaceContext, snapshot_id: UUID, owner_ref: str
) -> SealedGraphSubject:
    """Use the exact visible source record and keep its spelling as provenance."""
    ref = parse_ref(owner_ref)
    if ref.kind == "type":
        source_sql = "JOIN syn_types o ON o.workspace_id=s.workspace_id AND o.snapshot_id=s.id "
        match_sql = "split_part(o.ref,'/',4)=%s"
        target = type_identity(ref)
    else:
        source_sql = "JOIN syn_objects o ON o.workspace_id=s.workspace_id AND o.snapshot_id=s.id "
        match_sql = "o.ref=%s"
        target = str(ref)
    row = connection.execute(
        "SELECT s.namespace_id,s.repository_id,o.ref,o.source_id FROM syn_snapshots s "
        "JOIN syn_snapshot_seals seal ON seal.workspace_id=s.workspace_id AND seal.snapshot_id=s.id "
        + source_sql
        + "WHERE s.workspace_id=%s AND s.id=%s AND "
        + match_sql,
        (actor.workspace_id, snapshot_id, target),
    ).fetchone()
    if row is None:
        raise ScopeDeniedError("Sealed memory subject is unavailable")
    return SealedGraphSubject(
        workspace_id=actor.workspace_id,
        namespace_id=row["namespace_id"],
        repository_id=row["repository_id"],
        snapshot_id=snapshot_id,
        source_id=row["source_id"],
        source_ref=parse_ref(row["ref"]),
    )
