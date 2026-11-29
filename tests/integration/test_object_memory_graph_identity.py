"""Resolve graph owners from actual sealed sources using restricted database roles."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid5

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.syn import SYN_KINDS, SynnyRef, SynRef
from potbot.memory.graph_subjects import resolve_sealed_graph_subject
from tests.integration.test_syn_service import ROOT, _import, _object, _service, _snapshot
from tests.integration.test_workflow_memory_admission import SUBJECT, _decide, _propose, _workflow
from tests.integration.test_workflow_memory_admission import rig as rig

pytestmark = pytest.mark.postgres


def test_every_native_kind_keeps_graph_identity_separate_from_source_revision(app_env):
    service = _service(app_env)
    snapshot = _snapshot(
        objects=tuple(_object(f"syn://{kind}/test-root", ROOT) for kind in SYN_KINDS - {"type"})
    )
    first, proof = _import(app_env, service, snapshot)
    alias = SynnyRef("synny://type/test-root")
    revised = replace(
        snapshot,
        source_label="another source revision",
        types=(replace(snapshot.types[0], ref=alias), *snapshot.types[1:]),
    )
    second, _ = _import(app_env, service, revised)
    separate, _ = _import(app_env, service, revised, namespace="separate")
    actor = app_env.context
    with app_env.db.transaction(actor) as connection:
        seen = set()
        for kind in SYN_KINDS:
            ref = SynRef(f"syn://{kind}/test-root")
            before = resolve_sealed_graph_subject(connection, actor, first, ref)
            after = resolve_sealed_graph_subject(connection, actor, second, ref)
            other = resolve_sealed_graph_subject(connection, actor, separate, ref)
            assert before.source_ref == ref
            assert (before.snapshot_id, after.snapshot_id) == (first, second)
            assert before.source_id != after.source_id
            assert before.repository_id == app_env.repository_id
            assert before.namespace_id == UUID(proof["scope"]["namespace_id"])
            assert before.graph_id == after.graph_id != other.graph_id
            assert before.owner_ref == after.owner_ref == ref
            assert before.graph_id not in seen
            seen.add(before.graph_id)
        canonical = resolve_sealed_graph_subject(connection, actor, second, ROOT)
        alternate = resolve_sealed_graph_subject(connection, actor, second, alias)
        assert canonical == alternate
        assert canonical.source_type_ref == ROOT and canonical.source_object_ref is None
        protected = resolve_sealed_graph_subject(
            connection, actor, second, "syn://type/potbot-data-record"
        )
        assert protected.source_type_ref == "synny://type/potbot-data-record"
        assert protected.owner_ref == "syn://type/potbot-data-record"
        assert connection.execute("SELECT 1 FROM object_memory_graphs").fetchone() is None


def test_lookup_refuses_missing_malformed_and_cross_workspace_sources(app_env):
    snapshot, _ = _import(app_env, _service(app_env))
    actor = app_env.context
    with app_env.db.transaction(actor) as connection:
        first = resolve_sealed_graph_subject(connection, actor, snapshot, "syn://thing/a-1")
        second = resolve_sealed_graph_subject(connection, actor, snapshot, "syn://thing/a_1")
        assert first.source_object_ref == "syn://thing/a-1"
        assert first.graph_id != second.graph_id
        with pytest.raises(InvalidInputError):
            resolve_sealed_graph_subject(connection, actor, snapshot, "synny://thing/a-1")
        with pytest.raises(ScopeDeniedError):
            resolve_sealed_graph_subject(connection, actor, snapshot, "syn://thing/unknown")

    with app_env.other_db.transaction(app_env.other_context) as connection:
        with pytest.raises(ScopeDeniedError):
            resolve_sealed_graph_subject(connection, app_env.other_context, snapshot, ROOT)


def test_workflow_admission_uses_the_existing_graph_id_and_private_binding(app_env, rig):
    runtime, _, memory, snapshot = rig
    workflow, _ = _workflow(rig, "stable-graph-id")
    proposal = _propose(rig, workflow)
    assert _propose(rig, workflow) == proposal
    decision = _decide(rig, proposal)
    assert decision["decision"] == "accepted"
    actor = runtime.actor
    with app_env.db.transaction(actor) as connection:
        subject = resolve_sealed_graph_subject(connection, actor, snapshot, SUBJECT)
        legacy_id = uuid5(actor.workspace_id, f"object-memory:{subject.namespace_id}:{SUBJECT}")
        assert subject.graph_id == legacy_id
        row = connection.execute(
            "SELECT graph_id,principal_id FROM memory_items WHERE id=%s",
            (UUID(proposal["item_id"]),),
        ).fetchone()
        assert row == {"graph_id": legacy_id, "principal_id": actor.principal_id}
    assert memory.head(actor, UUID(proposal["item_id"]))["head"]["proposal"] == proposal
