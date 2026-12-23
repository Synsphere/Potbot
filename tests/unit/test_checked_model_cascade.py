from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller.checked_reasoning import CheckedReasoning
from potbot.controller.routed_reasoning import RoutedReasoning
from potbot.domain.auth import WorkspaceContext
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.evaluation.routing_evidence import Candidate
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.persistence.schema import application_migrations


class DB:
    def __init__(self, confirmed):
        self.confirmed = confirmed

    @contextmanager
    def transaction(self, actor):
        yield self

    def execute(self, sql, params):
        assert (
            "routed_reasoning_cascade_confirmed" in sql
            or "routed_reasoning_cascade_undispatched" in sql
        )
        return SimpleNamespace(fetchone=lambda: {"confirmed": self.confirmed})


def scenario(confirmed=True):
    actor = WorkspaceContext(uuid4(), uuid4())
    first = Candidate("ollama", "small", "a" * 64, ("planning",))
    second = Candidate("ollama", "large", "b" * 64, ("planning",))
    third = Candidate("openai", "external", "c" * 64, ("planning",))
    ids = [str(uuid4()) for _ in range(3)]
    episode = str(uuid4())

    def option(i, candidate):
        return {
            "policy_id": ids[i],
            "request": {
                "job_type": "model.generate",
                "episode_id": episode,
                "input": {"max_output_tokens": 64},
                "selected_models": [
                    {"provider": candidate.provider, "model": candidate.name, "role": "planning"}
                ],
            },
        }

    stage = {"role": "hypothesis_generator", **option(0, first)}
    row = {
        "id": uuid4(),
        "stage_index": 0,
        "decision_id": uuid4(),
        "plan": {"task": "test", "constraints": [], "evidence": [], "stages": [stage]},
        "effective_stage": stage,
        "results": [],
        "operator_constraints": None,
        "is_retry": False,
        "route_choices": {
            "stages": {
                "hypothesis_generator": {
                    "qualification": {
                        "specialization": "planning",
                        "difficulty": "complex",
                        "ordered_policy_ids": ids,
                    },
                    "runtime_pins": dict(
                        zip(
                            ids,
                            [route_runtime_identity(actor, c) for c in (first, second, third)],
                            strict=True,
                        )
                    ),
                    "fallback_requests": [option(1, second), option(2, third)],
                }
            }
        },
    }
    controller = object.__new__(RoutedReasoning)
    controller.database = DB(confirmed)
    controller.qualify = lambda *_: [first, second, third]
    return actor, row, controller, (first, second, third), ids


def test_exact_runtime_is_revalidated_not_just_model_tag():
    a, row, c, (first, second, _), _ = scenario()
    assert c._runtime_current(a, row, row["effective_stage"])
    c.qualify = lambda *_: [replace(first, revision="e" * 64), second]
    assert not c._runtime_current(a, row, row["effective_stage"])
    c.qualify = lambda *_: [replace(first, profile="changed"), second]
    assert not c._runtime_current(a, row, row["effective_stage"])
    c.qualify = lambda *_: [replace(first, granted=False)]
    assert not c._runtime_current(a, row, row["effective_stage"])


def test_confirmed_fallback_skips_unavailable_runtime_keeps_stage_and_limits():
    a, row, c, (first, _, third), ids = scenario()
    c.qualify = lambda *_: [first, third]
    seen = []
    c._begin = lambda actor, current, token, **kw: seen.append((actor, current, token, kw))
    c.inspect = lambda actor, run: {"state": "active", "run_id": str(run)}
    assert c._try_fallback(a, row, "test")["state"] == "active"
    picked = seen[0][3]
    assert picked["retry"] is False
    assert picked["stage"]["policy_id"] == ids[2]
    assert picked["stage"]["request"]["input"] == row["effective_stage"]["request"]["input"]
    assert picked["stage"]["role"] == row["effective_stage"]["role"]


@pytest.mark.parametrize("confirmed", [False, None])
def test_unconfirmed_result_is_never_replayed(confirmed):
    a, row, c, _, _ = scenario(confirmed)
    c._begin = lambda *_a, **_kw: pytest.fail("unsettled predecessor must never dispatch")
    assert c._try_fallback(a, row, "test") is None


def test_cascade_cannot_revisit_prior_attempt_or_unreviewed_candidate():
    a, row, c, _, _ = scenario()
    row["effective_stage"] = {
        **row["effective_stage"],
        **row["route_choices"]["stages"]["hypothesis_generator"]["fallback_requests"][-1],
    }
    c._begin = lambda *_a, **_kw: pytest.fail("no backward fallback")
    assert c._try_fallback(a, row, "test") is None


def test_missing_pin_fails_closed():
    a, row, c, _, _ = scenario()
    row["route_choices"]["stages"]["hypothesis_generator"].pop("runtime_pins")
    assert not c._runtime_current(a, row, row["effective_stage"])


def test_checked_controller_admits_owned_specialist_recipe_without_reasoning_only_filter():
    actor = WorkspaceContext(uuid4(), uuid4())

    class RecipeDB:
        @contextmanager
        def transaction(self, context):
            assert context == actor
            yield self

        def execute(self, sql, params):
            assert "p.principal_id=%s" in sql
            assert "p.manifest->>'role'=ANY" in sql
            assert params[-1] == list(MODEL_ROLES)
            return SimpleNamespace(
                fetchone=lambda: {"role": "critic", "specialization": "evaluation"}
            )

    controller = object.__new__(CheckedReasoning)
    controller.database = RecipeDB()
    assert controller._recipe_role(actor, uuid4()) == "critic"


def test_migration_preserves_receipt_fences_and_uses_effective_policy():
    migration = next(m for m in application_migrations() if m.version == 73)
    sql = "\n".join(migration.statements)
    for guard in (
        "routed_reasoning_effective_stage",
        "routed_reasoning_cascade_confirmed",
        "b.status='settled'",
        "i.status='completed'",
        "j.job_type='model.generate'",
        "routed_reasoning_task_current",
        "frozen alternative",
        "review_id",
        "runtime_pins",
        "routed_reasoning_verified_completion",
        "routed_reasoning_history_snapshot",
    ):
        assert guard in sql


def test_forward_repair_keeps_original_migration_immutable():
    migrations = application_migrations()
    old = next(m for m in migrations if m.version == 73)
    new = next(m for m in migrations if m.version == 74)
    original = next(
        s
        for s in old.statements
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_run_write(")
    )
    assert new.statements[:1] == (
        original.replace(
            "planned_stage->'model_requirement' - ARRAY['specialization','difficulty']",
            "(planned_stage->'model_requirement') - ARRAY['specialization','difficulty']",
            1,
        ),
    )

    decision = new.statements[1]
    assert "current_stage jsonb;" in decision
    assert "b.id::text=current_stage->>'policy_id'" in decision
    assert "current_stage:=current_stage||alternative" in decision
    assert "routed_reasoning_cascade_confirmed(prior_attempt)" in decision


def test_predispatch_without_decision_can_choose_only_a_frozen_later_runtime():
    a, row, c, (_, second, _), ids = scenario()
    row["decision_id"] = None
    c.qualify = lambda *_: [second]
    c.database = None  # No inference or predecessor allocation to inspect.
    seen = []
    c._begin = lambda _actor, _row, _token, **kw: seen.append(kw)
    c.inspect = lambda *_: {"state": "active"}
    assert c._try_fallback(a, row, "test") is None
    assert c._try_fallback(a, row, "test", predispatch=True) == {"state": "active"}
    assert seen[0]["stage"]["policy_id"] == ids[1]


def test_predispatch_rejects_unconfirmed_absence_of_external_dispatch():
    a, row, c, _, _ = scenario(False)
    c._begin = lambda *_a, **_kw: pytest.fail("Unproven zero dispatch")
    assert c._try_fallback(a, row, "test", predispatch=True) is None


def test_predispatch_migration_keeps_existing_confirmed_receipt_and_requires_no_hosted_requests():
    migration = next(m for m in application_migrations() if m.version == 75)
    sql = "\n".join(migration.statements)
    for guard in (
        "routed_reasoning_cascade_confirmed(prior_attempt)",
        "routed_reasoning_cascade_undispatched(prior_attempt)",
        "j.dispatched_at IS NULL",
        "j.state='failed'",
        "NOT j.cancellation_requested",
        "FROM hosted_requests h",
        "routed_reasoning_task_current",
    ):
        assert guard in sql
