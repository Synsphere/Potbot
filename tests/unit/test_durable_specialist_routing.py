from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.controller.atomic_tasks import ATOMIC_KINDS, atomic_specialization
from potbot.controller.reasoning_route_choices import split_route_choices
from potbot.domain.errors import InvalidInputError
from potbot.domain.jobs import selected_models
from potbot.domain.model_specialization import MODEL_ROLES, node_roles
from potbot.models.registry import DeploymentSpec
from potbot.persistence.schema import application_migrations


@pytest.mark.parametrize("role", MODEL_ROLES)
def test_durable_selection_supports_exact_specializations(role):
    row = {"provider": "ollama", "model": "exact:hash", "role": role}
    assert selected_models([row]) == [row]


def test_unknown_role_denied():
    with pytest.raises(InvalidInputError):
        selected_models([{"provider": "ollama", "model": "x", "role": "administrator"}])


def test_atomic_specialization_does_not_route_deterministic_or_tool_steps():
    assert atomic_specialization("compare_two_answers") == "evaluation"
    assert atomic_specialization("select_known_operation") == "tool_selection"
    assert atomic_specialization("rank_source_relevance") == "research"
    for kind in ATOMIC_KINDS:
        if kind.executor in ("deterministic", "admitted_cog"):
            assert atomic_specialization(kind.name) is None
        else:
            assert atomic_specialization(kind.name) in MODEL_ROLES
    with pytest.raises(InvalidInputError):
        atomic_specialization("run_arbitrary_script")


def test_critic_has_specific_or_legacy_role_but_not_unrelated_specializations():
    assert node_roles("critic") == ("evaluation", "reasoning")
    assert node_roles("synthesizer") == ("synthesis", "reasoning")
    assert node_roles("unknown") == ()


def _plan(role="evaluation"):
    episode = str(uuid4())

    def req(provider, model, r):
        return {
            "job_type": "model.generate",
            "episode_id": episode,
            "input": {"max_output_tokens": 16},
            "selected_models": [{"provider": provider, "model": model, "role": r}],
        }

    return {
        "stages": [
            {
                "role": "critic",
                "policy_id": str(uuid4()),
                "request": req("ollama", "small", "evaluation"),
                "fallbacks": [{"policy_id": str(uuid4()), "request": req("gemini", "large", role)}],
            }
        ]
    }


def test_explicit_cross_provider_alternative_keeps_same_workload():
    plan = _plan()
    normalized, alternatives, digest = split_route_choices(plan)
    assert normalized["stages"][0]["request"]["selected_models"][0]["provider"] == "ollama"
    assert alternatives["critic"][0]["request"]["selected_models"][0]["provider"] == "gemini"
    assert len(digest) == 64


def test_cross_provider_alternative_cannot_change_workload():
    with pytest.raises(InvalidInputError):
        split_route_choices(_plan("coding"))
    bad = _plan()
    bad["stages"][0]["fallbacks"][0]["request"]["input"]["max_output_tokens"] += 1
    with pytest.raises(InvalidInputError):
        split_route_choices(bad)


def test_new_migration_keeps_old_role_and_existing_effective_key_fence():
    migration = next(m for m in application_migrations() if m.version == 71)
    assert migration.version == 71
    sql = migration.statements[0]
    assert "ordered_role='critic' AND p.manifest->>'role'='evaluation'" in sql
    assert "p.manifest->>'role'='reasoning'" in sql
    assert "routed_reasoning_effective_key" in sql


def test_configuration_identity_separates_resource_and_weight_configuration():
    base = DeploymentSpec(
        canonical_model="demo",
        weights_digest="a" * 64,
        backend="llama",
        backend_version="1",
        quantization="Q5",
        tokenizer_revision="b" * 40,
        chat_template_digest="c" * 64,
        output_adapter="json",
        tool_protocol="none",
        usable_context_tokens=2048,
        max_output_tokens=256,
        prompt_versions=(("evaluation", "v1"),),
        roles=("evaluation",),
        response_schemas=("json",),
    )
    different_runner = replace(
        base,
        backend="other",
        backend_version="2",
        resource_profile_json='{"memory_bytes":123,"load_ms":1,"device":"gpu","measurement":"measured"}',
    )
    assert base.fingerprint != different_runner.fingerprint
    assert base.model_configuration_fingerprint == different_runner.model_configuration_fingerprint
    assert (
        replace(base, weights_digest="d" * 64).model_configuration_fingerprint
        != base.model_configuration_fingerprint
    )
    assert (
        replace(base, quantization="Q4").model_configuration_fingerprint
        != base.model_configuration_fingerprint
    )
    assert (
        replace(base, chat_template_digest="d" * 64).model_configuration_fingerprint
        != base.model_configuration_fingerprint
    )


def test_qualified_order_intersects_independently_reviewed_options():
    from potbot.controller.reasoning_route_choices import qualified_policy_order
    from potbot.evaluation.routing_evidence import Candidate

    plan = _plan()
    primary = plan["stages"][0]
    backup = primary["fallbacks"][0]
    choices = [primary, backup]
    small = Candidate("ollama", "small", "a" * 64, ("evaluation",))
    large = Candidate("gemini", "large", "b" * 64, ("evaluation",))
    outsider = Candidate("ollama", "unknown", "c" * 64, ("evaluation",))
    ids = [primary["policy_id"], backup["policy_id"]]
    assert qualified_policy_order(choices, ids, [outsider, large, small], "evaluation") == ids[::-1]
    assert qualified_policy_order(choices, ids[:1], [large, small], "evaluation") == ids[:1]
    assert qualified_policy_order(choices, ids, [replace(small, granted=False)], "evaluation") == []
    assert (
        qualified_policy_order(choices, ids, [replace(small, roles=("coding",))], "evaluation")
        == []
    )
