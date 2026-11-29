"""Selected native results can support an owned atomic workflow review."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from potbot.cogs.contracts import CogSignature, TypedCogValue
from potbot.controller.atomic_graph_runtime import AtomicGraphService, AtomicLaunchBinding
from potbot.controller.atomic_scheduler import AtomicAdmissionPlanner, ProposedLeaf, RegisteredLeaf
from potbot.controller.atomic_tasks import AtomicOperation, TaskGraph
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.domain.syn import SynRef
from tests.integration.test_task_execution import checked, selected_native

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("accepted", [True, False])
def test_workflow_review_uses_owned_verified_results_for_all_leaves(
    app_env, tmp_path, monkeypatch, accepted
):
    value = selected_native(app_env, tmp_path, monkeypatch)
    graph = TaskGraph("Review two dependent native results")
    graph.decompose("root", (("read", "Read once", ()), ("verify", "Read after", ("read",))))
    operation_name = "read_artifact_range"
    operations = {
        operation_name: RegisteredLeaf(
            AtomicOperation(operation_name, "execution", 8192, 1000),
            CogSignature(
                SynRef("syn://cog/fixture"),
                "syn://type/potbot-atomic-cog",
                "syn://type/in",
                "syn://type/out",
                "potbot.cogs.execution.atomic",
                1,
            ),
        )
    }
    planner = AtomicAdmissionPlanner(graph, operations)
    request = value.spec["input"]
    planner.admit(
        tuple(
            ProposedLeaf(name, operation_name, TypedCogValue(request["type_ref"], request["value"]))
            for name in ("read", "verify")
        )
    )
    checks = {}
    for name in ("read", "verify"):
        if name == "verify" and not accepted:
            value.acceptance["assertions"][0]["value"] = False
        checks[name] = checked(value, key=f"selected-atomic-{name}")
    bindings = {
        name: AtomicLaunchBinding(
            check["operationId"], UUID(check["job"]["id"]), check["binding"]["request"]
        )
        for name, check in checks.items()
    }

    service = AtomicGraphService(app_env.db, artifacts=value.artifacts)
    graph_id = uuid4()
    service.admit(value.actor, graph_id, planner, bindings)
    with pytest.raises(StateMismatchError, match="settled successful run"):
        service.review_reuse(value.actor, graph_id)
    with pytest.raises(ScopeDeniedError):
        AtomicGraphService(app_env.other_db).review_reuse(app_env.other_context, graph_id)

    for name in ("read", "verify"):
        launches = service.launch_ready(value.actor, graph_id, setup_token=value.token[0])
        assert [entry["node_id"] for entry in launches] == [name]
        done = value.runner.run_once(value.actor, f"verified-atomic-{name}")
        assert done["id"] == launches[0]["job"]["id"] and done["state"] == "succeeded", done

    assert service.inspect(value.actor, graph_id)["outcome"] == "succeeded"
    if accepted:
        review = service.review_reuse(value.actor, graph_id)
        assert review["admission"] == "operator_review_required"
        assert review["review_sha256"] == content_hash(
            {key: item for key, item in review.items() if key != "review_sha256"}
        )
        assert [step["node_id"] for step in review["steps"]] == ["read", "verify"]
        assert review["steps"][1]["dependencies"] == ["read"]
        assert [step["acceptance_sha256"] for step in review["steps"]] == [
            check["binding"]["acceptanceSha256"] for check in checks.values()
        ]
        assert service.review_reuse(value.actor, graph_id) == review
        for field in ('"request"', '"value"', '"output"', '"setup_token"'):
            assert field not in canonical_json(review)
        service.interrupt(value.actor, graph_id)
        with pytest.raises(StateMismatchError, match="settled successful run"):
            service.review_reuse(value.actor, graph_id)
    else:
        with pytest.raises(StateMismatchError, match="passing independent result verification"):
            service.review_reuse(value.actor, graph_id)
    assert value.executions == ["syn://thing/fixture", "syn://thing/fixture"]
