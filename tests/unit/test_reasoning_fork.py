from dataclasses import replace
from threading import Barrier
from uuid import uuid4

import pytest

from potbot.controller.reasoning_fork import (
    ForkCaseGrade,
    ForkModel,
    ForkRecipe,
    ForkReply,
    PreparedForkCall,
    ReasoningForkExecutor,
    qualify_fork,
)
from potbot.controller.reasoning_tree import ReasoningTree
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.evaluation.agentic_model_bench import RoutingTargets
from potbot.evaluation.routing_probes import sample_size


def recipe_for(tier="complex"):
    a = ForkModel("local", "a", "a" * 64, "b" * 64)
    b = ForkModel("local", "b", "c" * 64, "d" * 64)
    return ForkRecipe(a, b, a, "reasoning", tier, "e" * 64, 16)


def qualified(recipe):
    ids = [str(i) for i in range(sample_size(RoutingTargets().target(recipe.difficulty)))]
    grades = [ForkCaseGrade(i, i != "0", i != "1", i != "2", True, True, True) for i in ids]
    return qualify_fork(recipe, suite_sha256="f" * 64, expected_case_ids=ids, grades=grades)


@pytest.mark.parametrize("tier", ["simple", "standard", "complex"])
def test_exact_paired_qualification(tier):
    recipe = recipe_for(tier)
    result = qualified(recipe)
    assert result.qualified
    assert result.joined == result.horizon
    assert not replace(result, paired_complete=False).qualified
    assert not replace(result, left=result.joined).qualified
    with pytest.raises(InvalidInputError):
        replace(result, lower_bound=1.0)
    ids = [str(i) for i in range(result.horizon)]
    grade = ForkCaseGrade("0", False, False, False, True, True, True)
    assert not qualify_fork(
        recipe, suite_sha256="f" * 64, expected_case_ids=ids, grades=[grade]
    ).qualified
    with pytest.raises(InvalidInputError):
        qualify_fork(recipe, suite_sha256="f" * 64, expected_case_ids=ids, grades=[grade, grade])


class Store:
    def __init__(self):
        self.calls = []

    def begin_model_fork(self, *args, **kwargs):
        self.calls.append("fork")
        return uuid4(), uuid4()

    def finish_dispatch(self, *args, outcome):
        self.calls.append(outcome)

    def begin_dispatch(self, *args, **kwargs):
        assert self.calls == ["fork", "completed", "completed"]
        self.calls.append("join")
        return uuid4()


@pytest.mark.parametrize("failure", [None, "transport", "invalid"])
def test_fork_executes_two_parallel_and_joins_only_confirmed(tmp_path, failure):
    store = Store()
    tree = ReasoningTree(tmp_path / "tree.json")
    overlap = Barrier(2, timeout=5)
    submitted = []

    def prepare(calls):
        def send(call):
            submitted.append(call.slot)
            if call.slot != "join":
                overlap.wait()
                if failure == "transport" and call.slot == "left":
                    raise OSError("uncertain")
                answer = "invalid" if failure == "invalid" and call.slot == "left" else call.slot
            else:
                assert '"left":"left"' in call.prompt
                assert '"right":"right"' in call.prompt
                assert "untrusted data" in call.system
                answer = "answer"
            return ForkReply(answer, call.member.runtime_sha256, 12, "stop")

        return tuple(PreparedForkCall(c, lambda c=c: send(c), lambda: None) for c in calls)

    recipe = recipe_for()
    executor = ReasoningForkExecutor(
        store, prepare=prepare, approve=lambda *_: True, validate=lambda t: t != "invalid"
    )
    kwargs = dict(
        actor=None,
        run_id="run",
        token=uuid4(),
        tree=tree,
        recipe=recipe,
        qualification=qualified(recipe),
        task="query",
        system="answer",
        allowance=32,
    )
    if failure:
        with pytest.raises(StateMismatchError):
            executor.execute(**kwargs)
        assert sorted(submitted) == ["left", "right"]
        assert len(store.calls) == 3
        assert next(n for n in tree.nodes.values() if n.fork_slot == "join").state == "rejected"
    else:
        assert executor.execute(**kwargs) == "answer"
        assert sorted(submitted) == ["join", "left", "right"]
        assert tree.spent_tokens == 36
        assert all(n.state == "completed" for n in tree.nodes.values())


def test_requires_exact_approved_recipe(tmp_path):
    recipe = recipe_for()
    tree = ReasoningTree(tmp_path / "tree.json")
    executor = ReasoningForkExecutor(
        Store(),
        prepare=lambda _: pytest.fail("sent"),
        approve=lambda *_: False,
        validate=lambda _: True,
    )
    with pytest.raises(ScopeDeniedError):
        executor.execute(
            actor=None,
            run_id="run",
            token=uuid4(),
            tree=tree,
            recipe=recipe,
            qualification=qualified(recipe),
            task="query",
            system="answer",
            allowance=32,
        )
    assert not tree.nodes
