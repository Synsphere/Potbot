"""Durable causal boundary for parallel reasoning model calls."""

from uuid import uuid4

import pytest

from potbot.controller.reasoning_runtime import PostgresReasoningStore, PostgresSteeringInbox
from potbot.controller.reasoning_tree import ReasoningTree
from potbot.domain.errors import StateMismatchError

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("uncertain", [False, True])
def test_parallel_receipts_barrier(app_env, tmp_path, uncertain):
    ctx = app_env.context
    run_id = uuid4().hex
    store = PostgresReasoningStore(app_env.db)
    inbox = PostgresSteeringInbox(app_env.db)
    token = store.start(ctx, run_id)
    tree = ReasoningTree(
        tmp_path / "tree.json", checkpoint=lambda s: store.checkpoint(ctx, run_id, token, s)
    )
    left, right, join = tree.add_model_fork("a" * 64, ("a", "b", "a"), allowances=(32, 32, 32))
    assert tree.claim(left.id)
    assert tree.claim(right.id)
    assert tree.claim(join.id) is None
    with pytest.raises(StateMismatchError):
        store.begin_dispatch(ctx, run_id, token, node_id=left.id, kind="model", context_epoch=0)
    first, second = store.begin_model_fork(
        ctx, run_id, token, node_ids=(left.id, right.id), fork_id=left.fork_id, context_epoch=0
    )
    request = inbox.submit(ctx, run_id, request_id="later", prompt="Add edge-case handling")
    deferred = request["components"][0]
    assert deferred["predecessor"] == {"kind": "dispatch", "id": str(first)}
    store.finish_dispatch(ctx, run_id, token, first, outcome="completed")
    tree.finish(left.id, left.claim_token, "a", tokens=4)
    assert tree.claim(join.id) is None
    assert store.inspect(ctx, run_id)["active_dispatch_id"] == str(first)
    assert inbox.component_readiness(ctx, run_id, deferred) == "waiting"
    with pytest.raises(StateMismatchError, match="fork"):
        inbox.resolve_component(ctx, run_id, token, request, deferred["id"], {"status": "applied"})
    store.finish_dispatch(
        ctx, run_id, token, second, outcome="indeterminate" if uncertain else "completed"
    )
    assert store.inspect(ctx, run_id)["active_dispatch_id"] is None
    if uncertain:
        tree.confirm_indeterminate(right.id, "unknown")
        assert tree.claim(join.id) is None
        assert inbox.component_readiness(ctx, run_id, deferred) == "blocked"
        with pytest.raises(StateMismatchError, match="fork"):
            inbox.resolve_component(
                ctx, run_id, token, request, deferred["id"], {"status": "applied"}
            )
    else:
        tree.finish(right.id, right.claim_token, "b", tokens=4)
        assert inbox.component_readiness(ctx, run_id, deferred) == "ready"
        inbox.resolve_component(ctx, run_id, token, request, deferred["id"], {"status": "applied"})
        assert tree.claim(join.id)
        third = store.begin_dispatch(
            ctx, run_id, token, node_id=join.id, kind="model", context_epoch=0
        )
        store.finish_dispatch(ctx, run_id, token, third, outcome="completed")
        tree.finish(join.id, join.claim_token, "answer", tokens=4)
    with pytest.raises(StateMismatchError):
        store.begin_model_fork(
            ctx, run_id, token, node_ids=(left.id, right.id), fork_id=left.fork_id, context_epoch=0
        )


@pytest.mark.parametrize("uncertain", [False, True])
def test_ten_way_group_is_atomic_and_waits_for_every_receipt(app_env, tmp_path, uncertain):
    ctx = app_env.context
    run_id = uuid4().hex
    store = PostgresReasoningStore(app_env.db)
    inbox = PostgresSteeringInbox(app_env.db)
    token = store.start(ctx, run_id)
    tree = ReasoningTree(
        tmp_path / "ten.json", checkpoint=lambda s: store.checkpoint(ctx, run_id, token, s)
    )
    nodes = tree.add_model_fork(
        "a" * 64, tuple(f"branch-{i}" for i in range(10)) + ("branch-0",), allowances=(32,) * 11
    )
    branches, join = nodes[:-1], nodes[-1]
    for n in branches:
        assert tree.claim(n.id)
    assert tree.claim(join.id) is None
    with pytest.raises(StateMismatchError):
        store.begin_model_fork(
            ctx,
            run_id,
            token,
            node_ids=tuple(n.id for n in branches[:-1]),
            fork_id=branches[0].fork_id,
            context_epoch=0,
        )
    receipts = store.begin_model_fork(
        ctx,
        run_id,
        token,
        node_ids=tuple(n.id for n in branches),
        fork_id=branches[0].fork_id,
        context_epoch=0,
    )
    assert len(receipts) == 10
    request = inbox.submit(ctx, run_id, request_id="later", prompt="Add edge-case handling")
    component = request["components"][0]
    for n, receipt in zip(branches[:-1], receipts[:-1], strict=True):
        store.finish_dispatch(ctx, run_id, token, receipt, outcome="completed")
        tree.finish(n.id, n.claim_token, "ok", tokens=2)
        assert tree.claim(join.id) is None
        assert inbox.component_readiness(ctx, run_id, component) == "waiting"
    assert store.inspect(ctx, run_id)["active_dispatch_id"] == str(receipts[0])
    store.finish_dispatch(
        ctx, run_id, token, receipts[-1], outcome="indeterminate" if uncertain else "completed"
    )
    if uncertain:
        tree.confirm_indeterminate(branches[-1].id, "unknown")
        assert tree.claim(join.id) is None
        assert inbox.component_readiness(ctx, run_id, component) == "blocked"
    else:
        tree.finish(branches[-1].id, branches[-1].claim_token, "ok", tokens=2)
        assert inbox.component_readiness(ctx, run_id, component) == "ready"
        assert tree.claim(join.id)
        result = store.begin_dispatch(
            ctx, run_id, token, node_id=join.id, kind="model", context_epoch=0
        )
        store.finish_dispatch(ctx, run_id, token, result, outcome="completed")
        tree.finish(join.id, join.claim_token, "answer", tokens=2)
