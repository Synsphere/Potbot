"""Controller projections, held-out labels and old checked-answer compatibility."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_experiments import freeze_atomic_experiment
from potbot.evaluation.agentic_model_bench import (
    ModelTarget,
    RoleSuite,
    prompt_for_case,
    rubric_score,
)
from potbot.evaluation.research_context_bench import JUDGMENT_CONTRACT, RESEARCH_ARMS
from potbot.models.prompt_compiler import compile_reasoning_prompt
from potbot.models.reasoning_fact_check import fact_check, verify_fact_answer
from potbot.models.research_step import RESEARCH_FACTS, prepare_research_evidence

EXAMPLES = Path(__file__).resolve().parents[2] / "examples/agentic-benchmark"


def project(facts):
    return prepare_research_evidence({"schema": RESEARCH_FACTS, "facts": facts})["facts"]


def test_previous_failure_replay_accepts_every_tie_and_the_threshold():
    suite = RoleSuite.from_dict(
        json.loads((EXAMPLES / "checked-research-development.json").read_bytes())
    )
    winners = []
    for case in suite.cases:
        check = case.context["answer_check"]
        result = project(check)
        if check["kind"] == "counts":
            verify_fact_answer(check, json.dumps({"counts": result["counts"]}))
        else:
            answers = result["lowest_cost_ids"]
            winners.append(answers)
            for row in result["eligible_records"]:
                if row["id"] in answers:
                    verify_fact_answer(
                        check,
                        json.dumps(
                            {
                                "record_id": row["id"],
                                "cost": row["cost"],
                                "capacity": row["capacity"],
                            }
                        ),
                    )
    assert winners == [["oak"], ["west", "east"]]


@pytest.mark.parametrize("records", [[], [{"id": "a", "cost": 0, "capacity": 3}]])
def test_no_eligible_offer_has_no_winner_and_no_graded_answer(records):
    check = {"kind": "minimum_cost", "minimum_capacity": 4, "records": records}
    assert project(check) == {
        "kind": "minimum_cost",
        "minimum_capacity": 4,
        "eligible_records": [],
        "lowest_cost_ids": [],
    }
    with pytest.raises(InvalidInputError):
        fact_check(check)


def test_observed_zero_is_distinct_from_missing_data_and_rejects_derived_inputs():
    valid = {"kind": "counts", "labels": ["a", "b"], "values": []}
    assert project(valid)["counts"] == {"a": 0, "b": 0}
    for bad in (
        valid | {"values": None},
        valid | {"values": ["c"]},
        valid | {"counts": {"a": 999}},
    ):
        with pytest.raises(InvalidInputError):
            project(bad)
    with pytest.raises(InvalidInputError):
        prepare_research_evidence(
            {"schema": RESEARCH_FACTS, "facts": valid, "eligible_records": []}
        )
    raw = {"facts": valid, "quote": "The status is contested"}
    assert prepare_research_evidence(raw) == raw


def test_compaction_cannot_bypass_original_packet_size():
    label = "x" * 64
    record = {
        "schema": RESEARCH_FACTS,
        "facts": {"kind": "counts", "labels": [label], "values": [label] * 32},
    }
    with pytest.raises(InvalidInputError):
        compile_reasoning_prompt(
            model="small", role="synthesizer", task="Check", evidence=(record,) * 64
        )


def test_same_source_judgment_task_and_schema_in_both_arms_without_gold():
    suite = RoleSuite.from_dict(
        json.loads((EXAMPLES / "research-source-judgments.json").read_bytes())
    )
    for case in suite.cases:
        packets = [prompt_for_case("small", case, arm) for arm in RESEARCH_ARMS]
        assert packets[0].system == packets[1].system
        assert packets[0].output_spec.schema() == packets[1].output_spec.schema()
        assert packets[0].identity != packets[1].identity
        facts = case.context["research_facts"]
        for index, prompt in enumerate(packets):
            first = {"facts": facts} if not index else {"schema": RESEARCH_FACTS, "facts": facts}
            direct = compile_reasoning_prompt(
                model="small",
                role="synthesizer",
                task=case.task,
                evidence=(first, *case.context["sources"]),
                constraints=(JUDGMENT_CONTRACT,),
            )
            assert direct.identity == prompt.identity
            changed_gold = (
                {"judgment": "insufficient", "source_id": "none"}
                if case.expected["judgment"] != "insufficient"
                else {"judgment": "supported", "source_id": case.context["sources"][0]["id"]}
            )
            alternative = replace(case, expected=changed_gold)
            assert prompt_for_case("small", alternative, RESEARCH_ARMS[index]) == prompt
            assert rubric_score(case, json.dumps(changed_gold)) == 0
            user = json.loads(prompt.user.split("\n", 1)[1])
            assert user["evidence"][1:] == case.context["sources"]
            assert "expected" not in user and user["context"] == {}
        assert rubric_score(case, json.dumps(case.expected)) == 1
        wrong = case.expected | {"source_id": "missing"}
        assert rubric_score(case, json.dumps(wrong)) == 0


def test_freeze_rejects_missing_arm_mixed_inputs_and_case_rewording():
    suite = RoleSuite.from_dict(
        json.loads((EXAMPLES / "research-source-judgments.json").read_bytes())
    )
    case = suite.cases[0]
    target = ModelTarget(
        "tiny",
        "tiny",
        "loopback_openai",
        ("synthesis",),
        "pin",
        base_url="http://127.0.0.1:9999/v1",
    )
    for cases, arms in (
        ((case,), RESEARCH_ARMS[:1]),
        ((case, replace(case, id="copy", task="Reworded")), RESEARCH_ARMS),
        ((replace(case, context=case.context | {"answer": "leak"}),), RESEARCH_ARMS),
        (
            (replace(case, context=case.context | {"sources": [case.context["sources"][0]] * 2}),),
            RESEARCH_ARMS,
        ),
    ):
        with pytest.raises(InvalidInputError):
            freeze_atomic_experiment(
                RoleSuite("cases", cases),
                [target],
                variants=arms,
                repeat=1,
                shuffle_seed=3,
                evidence=dict.fromkeys(
                    (
                        "candidate_package",
                        "gold_review",
                        "dataset_card",
                        "deployment_bindings",
                        "review_bundle",
                    )
                ),
            )


def test_field_diagnostics_only_include_complete_pairs_and_reuse_the_score_parser():
    from potbot.evaluation.agentic_experiments import audit_atomic_experiment
    from potbot.evaluation.agentic_model_bench import Generation, observe_case
    from potbot.evaluation.checked_synthesis_bench import CHECKED_TRANSPORT

    case = RoleSuite.from_dict(
        json.loads((EXAMPLES / "research-source-judgments.json").read_bytes())
    ).cases[2]
    suite = RoleSuite("one", (case,))
    target = ModelTarget(
        "tiny",
        "tiny",
        "loopback_openai",
        ("synthesis",),
        "pin",
        base_url="http://127.0.0.1:9999/v1",
    )
    evidence = dict.fromkeys(
        ("candidate_package", "gold_review", "dataset_card", "deployment_bindings", "review_bundle")
    )
    plan = freeze_atomic_experiment(
        suite, [target], variants=RESEARCH_ARMS, repeat=2, shuffle_seed=4, evidence=evidence
    )
    rows = []
    for arm, trial, answer in [
        (RESEARCH_ARMS[0], 1, case.expected | {"source_id": "T1"}),
        (RESEARCH_ARMS[1], 1, case.expected),
        (RESEARCH_ARMS[0], 2, case.expected),
    ]:
        reply_text = json.dumps(answer)

        def generate(model, packet, reply=reply_text):
            return Generation(reply, 1, 2, 3, returned_model=model.model, origin=CHECKED_TRANSPORT)

        rows.append(
            observe_case(
                case=case,
                model=target,
                variant=arm,
                trial=trial,
                generate=generate,
                retain_response=True,
            ).to_dict()
        )
    report = {
        "schema_version": 1,
        "suite_sha256": suite.identity,
        "model_targets_sha256": plan["targets_sha256"],
        "experiment_plan_sha256": plan["plan_sha256"],
        "results": rows,
        "qualified": False,
        "auto_promoted": False,
    }
    (part,) = audit_atomic_experiment(plan, report, suite, [target], evidence=evidence)[
        "paired_research_context"
    ]
    assert (part["complete_pairs"], part["unresolved_pairs"], part["prepared_wins"]) == (1, 1, 1)
    assert part["complete_pair_arms"]["research_raw"]["field_passes"] == {
        "judgment": 1,
        "source_id": 0,
    }
    assert part["complete_pair_arms"]["research_prepared"]["field_passes"] == {
        "judgment": 1,
        "source_id": 1,
    }


def test_existing_generic_benchmark_can_use_untyped_research_facts():
    from potbot.evaluation.agentic_model_bench import RoleCase

    case = RoleCase(
        "generic",
        "synthesis",
        "Summarize",
        "exact_text",
        "unknown",
        context={"research_facts": "unverified"},
    )
    packet = prompt_for_case("tiny", case, "generic")
    assert json.loads(packet.user.split("\n", 1)[1])["context"] == case.context
