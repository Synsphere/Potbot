"""Real PostgreSQL applicability checks and dependency-targeted invalidation."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest

import potbot.memory.workflow_applicability as module
from potbot.api.atomic_graphs_cli import main as graphs_cli
from potbot.controller.information_needs import InformationNeedStore, NeedSpec
from potbot.domain.errors import RevisionConflictError, ScopeDeniedError
from potbot.memory.workflow_applicability import REVALIDATE, WorkflowApplicabilityService
from potbot.persistence.database import provision_principal
from tests.integration.test_workflow_memory_admission import _decide, _propose, _workflow
from tests.integration.test_workflow_memory_admission import rig as rig
from tests.unit.test_workflow_guards import PINS, guard

pytestmark = pytest.mark.postgres


def _coordinates(rig, done):
    runtime, _, _, _ = rig
    with runtime.env.db.transaction(runtime.actor) as conn:
        row = conn.execute(
            "SELECT e.id,e.repository_id FROM jobs j JOIN episodes e "
            "ON e.workspace_id=j.workspace_id AND e.id=j.episode_id WHERE j.id=%s",
            (done["id"],),
        ).fetchone()
    return row["repository_id"], row["id"]


def _approved(rig, graph, slug):
    proposal = _propose(rig, graph, key=slug)
    decision = _decide(rig, proposal)
    assert decision["decision"] == "accepted"
    return UUID(proposal["item_id"]), UUID(proposal["revision_id"])


def _resolved_need(runtime, episode):
    store = InformationNeedStore(runtime.env.db)
    saved = store.create(
        runtime.actor,
        episode,
        NeedSpec(
            "Which tool version can support this workflow?",
            "workflow reuse",
            ("reuse", "repeat"),
            ("verified version",),
            ("version matches the admitted result",),
            "fixture workflow",
        ),
        "workflow-applicability-fixture-need",
    )
    need = UUID(saved["id"])
    with runtime.env.db.transaction(runtime.actor) as conn:
        conn.execute("UPDATE need_status SET status='resolved' WHERE need_id=%s", (need,))
    return store, need


def test_only_changed_guard_revalidates_and_only_its_target_reopens_the_need(rig, app_env):
    from psycopg.conninfo import conninfo_to_dict

    runtime, _, memory, _ = rig
    graph, done = _workflow(rig, "guard-changed")
    repo, episode = _coordinates(rig, done)
    first, first_revision = _approved(rig, graph, "first-guard")
    second, second_revision = _approved(rig, graph, "second-guard")
    needs, need = _resolved_need(runtime, episode)
    service = WorkflowApplicabilityService(app_env.db, setup_token=lambda: runtime.token[0])
    actor, token = runtime.actor, runtime.token[0]
    old_decision = memory.head(actor, first)
    definition = guard("dependency_guarded", "version/potbot", "1")
    service.bind(
        actor,
        first,
        first_revision,
        definition,
        setup_token=token,
        need=need,
        need_target="installed",
    )
    service.bind(
        actor,
        second,
        second_revision,
        guard("general_procedure", "environment/os", "linux"),
        setup_token=token,
    )
    with pytest.raises(ScopeDeniedError):
        service.bind(actor, first, first_revision, definition, setup_token="x" * 32)
    first_manifest = {"pins": PINS, "facts": {"version/potbot": "1", "environment/os": "linux"}}

    def observe(target, manifest, predecessor=None):
        return service.observe(
            actor, repo, target, manifest, expected=predecessor, setup_token=token
        )

    initial = observe("installed", first_manifest)
    staging = observe("staging", first_manifest)
    checked = service.applicability(actor, first, "installed", assess=True)
    other = service.applicability(actor, second, "installed", assess=True)
    service.applicability(actor, first, "staging", assess=True)
    assert checked["status"] == other["status"] == "applicable"
    assert service.applicability(actor, first, "installed")["cache_hit"]

    unrelated = {"pins": PINS, "facts": {**first_manifest["facts"], "interface/log-format": "v2"}}
    unrelated_observation = observe("installed", unrelated, initial["observation_sha256"])
    assert unrelated_observation["revalidation"] == []
    assert (
        service.applicability(actor, first, "installed")["cache_sha256"] == checked["cache_sha256"]
    )

    changed = {"pins": PINS, "facts": {**unrelated["facts"], "version/potbot": "2"}}
    staged = observe("staging", changed, staging["observation_sha256"])
    assert staged["revalidation"][0]["revision_id"] == str(first_revision)
    assert staged["revalidation"][0]["resolved_need_reopened"] is False
    assert needs.inspect(actor, need)["status"] == "resolved"

    updated = observe("installed", changed, unrelated_observation["observation_sha256"])
    assert observe("installed", changed, unrelated_observation["observation_sha256"]) == updated
    assert service.target(actor, repo, "installed") == updated
    with pytest.raises(RevisionConflictError, match="observation changed"):
        observe("installed", first_manifest, initial["observation_sha256"])
    [request] = updated["revalidation"]
    assert request["revision_id"] == str(first_revision)
    assert request["changed_keys"] == ["version/potbot"]
    assert request["resolved_need_reopened"] is True
    reopened = needs.inspect(actor, need)
    assert reopened["status"] == "open" and reopened["update_token"] == 1
    assert service.applicability(actor, first, "installed")["status"] == "unknown_requires_check"
    assert service.applicability(actor, second, "installed") == {**other, "cache_hit": True}
    assert service.applicability(actor, first, "installed", assess=True)["status"] == "inapplicable"
    assert memory.head(actor, first) == old_decision

    restored = observe("installed", unrelated, updated["observation_sha256"])
    assert restored["revalidation"][0]["resolved_need_reopened"] is False
    assert service.applicability(actor, first, "installed")["status"] == "unknown_requires_check"
    fresh = service.applicability(actor, first, "installed", assess=True)
    assert fresh["status"] == "applicable" and fresh["cache_sha256"] != checked["cache_sha256"]

    secondary_role = conninfo_to_dict(app_env.other_db.dsn)["user"]
    peer = provision_principal(app_env.admin_dsn, "potbot", secondary_role, actor.workspace_id)
    with app_env.other_db.transaction(peer) as conn:
        for table in (
            "workflow_memory_targets",
            "workflow_memory_guards",
            "workflow_memory_assessments",
        ):
            assert conn.execute(f"SELECT * FROM {table}").fetchall() == []
        assert (
            conn.execute("SELECT id FROM outbox_jobs WHERE job_type=%s", (REVALIDATE,)).fetchall()
            == []
        )
        assert (
            conn.execute(
                "SELECT id FROM evidence_events WHERE event_type='workflow_memory_revalidation_requested'"
            ).fetchall()
            == []
        )


def test_cache_identity_changes_with_pins_and_evaluator_and_concurrent_reports_compare_and_swap(
    rig,
    app_env,
    monkeypatch,
    capsys,
):
    runtime, _, _, _ = rig
    graph, done = _workflow(rig, "cache-inputs")
    repo, _ = _coordinates(rig, done)
    item, revision = _approved(rig, graph, "cache-identity")
    actor, token = runtime.actor, runtime.token[0]
    service = WorkflowApplicabilityService(app_env.db, setup_token=lambda: token)
    no_guard = service.applicability(actor, item, "installed", assess=True)
    assert no_guard["reasons"] == [{"reason": "no_guard"}]
    service.bind(
        actor,
        item,
        revision,
        guard("project_convention", "contract/format", "v1"),
        setup_token=token,
    )

    def publish(pins, facts, expected=None):
        return service.observe(
            actor,
            repo,
            "installed",
            {"pins": pins, "facts": facts},
            expected=expected,
            setup_token=token,
        )

    empty = publish(PINS, {})
    unknown = service.applicability(actor, item, "installed", assess=True)
    assert unknown["status"] == "unknown_requires_check"
    facts = {"contract/format": "v1"}
    original = publish(PINS, facts, empty["observation_sha256"])
    first = service.applicability(actor, item, "installed", assess=True)
    assert first["status"] == "applicable"
    environment = {**PINS, "environment": "d" * 64}
    updated = publish(environment, facts, original["observation_sha256"])
    assert updated["revalidation"] == []
    second = service.applicability(actor, item, "installed", assess=True)
    assert second["status"] == "applicable" and second["cache_sha256"] != first["cache_sha256"]

    def change_contract(char):
        try:
            result = publish(
                {**environment, "contract": char * 64}, facts, updated["observation_sha256"]
            )
            return result["observation_sha256"]
        except RevisionConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change_contract, ("e", "f")))
    assert sum(result is not None for result in results) == 1
    third = service.applicability(actor, item, "installed", assess=True)
    assert third["cache_sha256"] != second["cache_sha256"]
    monkeypatch.setattr(module, "EVALUATOR", "potbot-workflow-applicability/test-v2")
    fourth = service.applicability(actor, item, "installed", assess=True)
    assert fourth["status"] == "applicable" and fourth["cache_sha256"] != third["cache_sha256"]

    monkeypatch.setattr(
        "potbot.api.atomic_graphs_cli.database_context", lambda _: (app_env.db, actor)
    )
    monkeypatch.setattr(module, "WorkflowApplicabilityService", lambda _: service)
    assert (
        graphs_cli(
            [
                "--workspace",
                str(actor.workspace_id),
                "--principal",
                str(actor.principal_id),
                "memory-applicability",
                str(item),
                "installed",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {**fourth, "cache_hit": True}
