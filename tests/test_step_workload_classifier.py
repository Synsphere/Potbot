from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.model_specialization import ModelRequirement
from potbot.domain.step_workload import Workload, WorkloadAdvice, resolve_advice
from potbot.evaluation.step_workload_bench import evaluate
from potbot.training.step_workload import Example, predict, read_examples, train

FACTS = dict(
    evidence_count=1,
    dependency_count=0,
    constraint_count=1,
    branch_count=1,
    conflict=False,
    uncertainty=False,
    external_action=False,
)
CORPUS = Path(__file__).parent / "fixtures" / "step_workload_train.jsonl"


def test_strict_facts_and_operation():
    for invalid in (
        dict(FACTS, evidence_count=True),
        dict(FACTS, conflict=1),
        dict(FACTS, dependency_count=-1),
        dict(FACTS, extra=0),
    ):
        with pytest.raises(InvalidInputError):
            Workload("Choose an appropriate tool", invalid)
    with pytest.raises(InvalidInputError):
        Workload.parse({"operation": "Summarize", "facts": FACTS, "payload": {}})
    with pytest.raises(InvalidInputError):
        Workload("x" * 513, FACTS)


def test_resolution_explicit_authoritative_and_node_scoped():
    advice = WorkloadAdvice("coding", "complex", 0.99, 0.99)
    assert resolve_advice(
        ModelRequirement("reasoning", "medium"), ("reasoning",), advice
    ) == ModelRequirement("reasoning", "standard")
    assert resolve_advice(ModelRequirement("reasoning"), ("reasoning",), advice) is None
    assert resolve_advice(
        ModelRequirement("reasoning"), ("reasoning",), advice, qualified=True
    ) == ModelRequirement("reasoning", "complex")
    assert resolve_advice(ModelRequirement(), ("reasoning",), advice, qualified=True) is None
    with pytest.raises(InvalidInputError):
        resolve_advice(ModelRequirement("coding"), ("reasoning",), advice, qualified=True)


def test_holdout_disjointness_and_determinism():
    rows, digest = read_examples(CORPUS)
    artifact = train(rows, digest)
    assert artifact == train(rows, digest)
    prediction = predict(artifact, Workload("Debug a failing Python function", FACTS))
    assert prediction.specialization == "coding"
    assert prediction.difficulty == "simple"
    for overlap in (
        rows[:1],
        [Example("new", rows[0].family, Workload("Other", FACTS), "reasoning", "simple")],
        [Example("new", "new", rows[0].workload, "reasoning", "simple")],
    ):
        with pytest.raises(InvalidInputError):
            evaluate(artifact, overlap)
    report = evaluate(
        artifact,
        [
            Example(
                "new", "new", Workload("Debug a failing Python function", FACTS), "coding", "simple"
            )
        ],
    )
    assert report["qualification_claim"] is False
    assert report["tiers"]["simple"]["exact"] == 1
    assert report["tiers"]["simple"]["diagnostic_threshold_met"] is False
