import json
import time
from dataclasses import asdict, replace
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.api.automatic_routing import AutomaticRouting
from potbot.controller.reasoning_fork import ForkCaseGrade, ForkModel, ForkRecipe, qualify_fork
from potbot.controller.reasoning_fork_registry import configuration, fork_contract, read_forks
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.evaluation.routing_evidence import Candidate, Score, Settings
from potbot.evaluation.routing_portable_receipts import route_runtime_identity
from potbot.evaluation.routing_probes import sample_size
from potbot.models.hosted_policy import HostedPolicy, RateRule


def test_registry_exact_approval_and_selection(tmp_path):
    ctx = WorkspaceContext(uuid4(), uuid4())
    role = "reasoning"
    candidates = [
        Candidate("openai", name, "a" * 64, (role, "adjudication"), profile=name)
        for name in ("a", "b")
    ]
    policy = HostedPolicy(
        True, tuple(RateRule("openai", c.name, 0, 0, (role, "adjudication")) for c in candidates)
    )
    options = {"temperature": 0.0, "top_p": 1.0}
    models = [
        ForkModel(
            c.provider,
            c.name,
            route_runtime_identity(ctx, c),
            configuration(c, policy, role, options, 32),
        )
        for c in candidates
    ]
    judge = replace(
        models[0],
        configuration_sha256=configuration(candidates[0], policy, "adjudication", options, 32),
    )
    recipe = ForkRecipe(
        models[0], models[1], judge, role, "simple", fork_contract("hypothesis_generator"), 32
    )
    ids = [str(i) for i in range(sample_size(99))]
    grades = [ForkCaseGrade(i, i != "0", i != "1", i != "0", True, True, True) for i in ids]
    evidence = qualify_fork(recipe, suite_sha256="b" * 64, expected_case_ids=ids, grades=grades)
    payload = {
        "schema_version": 1,
        "approvals": [
            dict(
                recipe=asdict(recipe),
                suite_sha256="b" * 64,
                expected_case_ids=ids,
                grades=[asdict(g) for g in grades],
                evidence_sha256=evidence.evidence_sha256,
                workspace_id=str(ctx.workspace_id),
                principal_id=str(ctx.principal_id),
                expires_at=time.time() + 300,
            )
        ],
    }
    path = tmp_path / "model-forks.json"
    path.write_text(json.dumps(payload))
    approvals = read_forks(path)
    assert approvals[0].qualification.qualified
    route = object.__new__(AutomaticRouting)
    route.context = ctx
    route.settings = Settings(specialized_routing=True)
    route.forks = approvals
    route.lock = Lock()
    route.scanned = time.monotonic()
    route.candidates = candidates
    route.scores = []  # Individual qualification not required.
    route._current = lambda: True
    route.directory = SimpleNamespace(policy=policy)
    route.discovery = SimpleNamespace(current=lambda *_, **__: True)
    assert not route.select_forks(ctx, "hypothesis_generator", "small question", options, 32)
    route.scores = [
        Score(
            candidates[0],
            "adjudication",
            "simple",
            99,
            total=sample_size(99),
            passed=sample_size(99),
        )
    ]
    chosen = route.select_forks(ctx, "hypothesis_generator", "small question", options, 32)
    assert len(chosen) == 1
    assert chosen[0].routes[2]["roles"] == ["adjudication"]
    assert [r["model"] for r in chosen[0].routes] == ["a", "b", "a"]
    assert not route.select_forks(
        ctx, "hypothesis_generator", "small question", {"temperature": 1.0, "top_p": 1.0}, 32
    )
    assert not route.select_forks(ctx, "synthesizer", "small question", options, 32)
    assert not route.select_forks(ctx, "hypothesis_generator", "small question", options, 31)
    route.candidates = [replace(candidates[0], granted=False), candidates[1]]
    assert not route.select_forks(ctx, "hypothesis_generator", "small question", options, 32)
    payload["approvals"][0]["grades"][0]["joined"] = False
    path.write_text(json.dumps(payload))
    with pytest.raises(InvalidInputError):
        read_forks(path)
