"""Deterministic model/role benchmarking, judge bias and monitoring safeguards."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import (
    Generation,
    ModelTarget,
    RoleCase,
    RoleSuite,
    RoutingTargets,
    benchmark_query_selectors,
    judge_agreement,
    judge_case,
    monitor_history,
    observe_case,
    prompt_for_case,
    rubric_score,
    summarise,
)
from potbot.evaluation.agentic_model_transport import validate_loopback_url
from potbot.evaluation.agentic_monitor import HealthEvent, review_health_events


def target(name: str = "small", roles: tuple[str, ...] = ("triage", "judge")) -> ModelTarget:
    return ModelTarget(
        name, "qwen3:0.6b", "loopback_openai", roles, "rev-1", base_url="http://127.0.0.1:11434/v1"
    )


def case() -> RoleCase:
    return RoleCase(
        "triage", "triage", "Return a JSON classification", "json_subset", {"route": "local"}
    )


def test_loopback_address_only_and_no_credentials() -> None:
    for bad in (
        "https://127.0.0.1:11434/v1",
        "http://example.com:11434/v1",
        "http://169.254.169.254:80/v1",
        "http://127.0.0.1:11434/admin",
        "http://user:password@localhost:11434/v1",
        "http://localhost/v1",
    ):
        with pytest.raises(InvalidInputError):
            validate_loopback_url(bad)
    assert validate_loopback_url("http://localhost:1234/v1")
    assert target().backend == "loopback_openai"


def test_suite_identity_and_no_hidden_answer_leak() -> None:
    suite = RoleSuite("tiny", (case(),))
    prompt = prompt_for_case(target().model, case(), "generic")
    assert "local" not in prompt.user
    assert "local" not in prompt.system.lower().split("benchmark task")[-1]
    assert suite.identity and suite.identity == RoleSuite("tiny", (case(),)).identity
    assert prompt.identity != prompt_for_case(target().model, case(), "model_role").identity


def test_rubrics_reject_wrong_claims_and_bool_for_int() -> None:
    assert rubric_score(case(), '{"route":"local", "other":"allowed"}') == 1
    assert rubric_score(case(), '{"route":"hosted"}') == 0
    assert rubric_score(case(), "not json") == 0
    numbers = RoleCase("numbers", "triage", "Return a number", "json_subset", {"count": 1})
    assert rubric_score(numbers, '{"count":true}') == 0
    assert rubric_score(numbers, '{"count":1}') == 1


@pytest.mark.parametrize(
    ("answer", "score"),
    [
        ('{"answer":42}', 1),
        ('```json\n{\n  "answer": 42\n}\n```', 1),
        (' ```json\r\n{"answer":42}\r\n```\n', 1),
        ('```json\n{"answer":43}\n```', 0),
        ('```json\n{"answer":true}\n```', 0),
        ("```json\n{42}\n```", 0),
        ('```json\n{"answer":0,"answer":42}\n```', 0),
        ('```json\n{"answer":42,"extra":1e999}\n```', 0),
        ('Answer:\n```json\n{"answer":42}\n```', 0),
        ('```json\n{"answer":42}\n```\n```json\n{"answer":42}\n```', 0),
        ('```python\n{"answer":42}\n```', 0),
    ],
)
def test_json_payload_rubric_only_unwraps_one_complete_json_code_block(
    answer: str, score: float
) -> None:
    trial = RoleCase("compute", "triage", "Compute 17 + 25.", "json_subset_payload", {"answer": 42})
    assert rubric_score(trial, answer) == score


def test_json_payload_contract_is_opt_in_and_does_not_disclose_the_answer() -> None:
    strict = RoleCase("compute", "triage", "Compute 17 + 25.", "json_subset", {"answer": 42})
    payload = replace(strict, grader="json_subset_payload")
    fenced = '```json\n{"answer":42}\n```'
    assert rubric_score(strict, fenced) == 0
    assert rubric_score(payload, fenced) == 1
    assert RoleSuite("tiny", (strict,)).identity != RoleSuite("tiny", (payload,)).identity
    model = target().model
    legacy_prompt = prompt_for_case(model, strict, "generic")
    new_prompt = prompt_for_case(model, payload, "generic")
    assert "without Markdown" in legacy_prompt.user
    assert "single Markdown json code block" in new_prompt.user
    assert "42" not in new_prompt.user + new_prompt.system
    assert new_prompt.identity != legacy_prompt.identity


def test_observation_records_hashes_and_no_answer_by_default() -> None:
    row = observe_case(
        model=target(),
        case=case(),
        variant="generic",
        trial=1,
        generate=lambda _m, _p: Generation('{"route":"local"}', 12, 30, 5),
    )
    assert row.score == 1
    assert row.output_sha256 and len(row.output_sha256) == 64
    assert row.response is None
    assert row.billed_microunits is None
    broken = observe_case(
        model=target(),
        case=case(),
        variant="generic",
        trial=1,
        generate=lambda _m, _p: (_ for _ in ()).throw(RuntimeError("secret")),
    )
    assert broken.status == "indeterminate" and broken.score is None
    assert "secret" not in json.dumps(broken.to_dict())


def test_no_routing_from_small_or_uncertain_samples() -> None:
    one = observe_case(
        model=target(),
        case=case(),
        variant="generic",
        trial=1,
        generate=lambda _m, _p: Generation('{"route":"local"}', 10),
    )
    assert summarise([one])["recommendations"]["triage"]["decision"] == "insufficient_evidence"
    incomplete = replace(one, status="indeterminate", score=None)
    many = [replace(one, trial=i) for i in range(12)] + [incomplete]
    assert summarise(many)["recommendations"]["triage"]["decision"] == "insufficient_evidence"
    unpaired_repeat = summarise([replace(one, trial=i) for i in range(12)])
    assert unpaired_repeat["recommendations"]["triage"]["decision"] == "insufficient_evidence"
    # A few cases or repeated copies cannot establish reliability.
    diverse = [replace(one, case_id=f"case-{n}", trial=i) for n in range(4) for i in range(3)]
    recommended = summarise(diverse)
    assert recommended["recommendations"]["triage"]["decision"] == "insufficient_evidence"
    assert recommended["recommendations"]["triage"]["automatically_promoted"] is False
    assert recommended["production_qualified"] is False


def routing_observations(count=100):
    base = observe_case(
        model=target(),
        case=case(),
        variant="generic",
        trial=1,
        generate=lambda m, _: Generation(
            '{"route":"local"}',
            20,
            input_tokens=10,
            output_tokens=3,
            billed_microunits=0,
            returned_model=m.model,
        ),
    )
    return [
        replace(base, case_id=str(i), input_sha256=f"{i:064x}", tier="small") for i in range(count)
    ]


@pytest.mark.parametrize(
    ("level", "count", "qualified"),
    [
        ("simple", 380, False),
        ("simple", 381, True),
        ("standard", 72, False),
        ("standard", 73, True),
        ("complex", 34, False),
        ("complex", 35, True),
    ],
)
def test_query_reliability_uses_distinct_inputs(level, count, qualified):
    rows = routing_observations(count)
    decisions = summarise(rows, difficulty_by_case={r.case_id: level for r in rows})[
        "recommendations"
    ]["triage"]
    assert (decisions["decision"] == "recommend_for_operator_review") is qualified
    assert decisions["target_percent"] == {"simple": 99, "standard": 95, "complex": 90}[level]
    assert not decisions["automatically_promoted"]


def test_query_targets_configurable_and_distinct_by_difficulty():
    rows = routing_observations(120)
    difficulty = {r.case_id: ("complex" if i < 60 else "standard") for i, r in enumerate(rows)}
    report = summarise(rows, difficulty_by_case=difficulty)
    levels = report["recommendations"]["triage"]["by_difficulty"]
    assert levels["complex"]["model_id"] == "small"
    assert levels["standard"]["decision"] == "insufficient_evidence"
    custom = RoutingTargets(simple=97, standard=93, complex=98)
    report = summarise(rows, difficulty_by_case=difficulty, routing_targets=custom)
    levels = report["recommendations"]["triage"]["by_difficulty"]
    assert levels["standard"]["model_id"] == "small"
    assert levels["complex"]["decision"] == "insufficient_evidence"
    assert report["routing_targets_percent"] == custom.percentages()
    with pytest.raises(InvalidInputError):
        summarise(rows, difficulty_by_case={"0": "unknown"})


@pytest.mark.parametrize("value", [True, 0, -1, 101, 95.5, "90"])
def test_query_targets_reject_ambiguous_percentages(value):
    with pytest.raises(InvalidInputError):
        RoutingTargets(standard=value)


def test_smallest_reliable_worker_then_measured_resource_use():
    large = routing_observations(160)
    small = [
        replace(
            r,
            tier="micro",
            model_id="light",
            model="light-v1",
            returned_model="light-v1",
            score=float(i > 0),
            elapsed_ms=25,
        )
        for i, r in enumerate(large)
    ]
    cheaper = [
        replace(r, model_id="efficient", model="fast", returned_model="fast", output_tokens=1)
        for r in small
    ]
    decision = summarise(large + small + cheaper)["recommendations"]["triage"]
    assert [row["model_id"] for row in decision["eligible"]] == ["efficient", "light", "small"]
    assert decision["model_id"] == "efficient"
    worse = [replace(r, score=float(i > 8)) for i, r in enumerate(cheaper)]
    assert summarise(large + worse)["recommendations"]["triage"]["model_id"] == "small"


@pytest.mark.parametrize(
    "change",
    [
        dict(input_sha256="a" * 64),
        dict(split="development"),
        dict(tier="unknown"),
        dict(grader="json_shape"),
        dict(returned_model="different"),
        dict(model_identity="unknown"),
        dict(output_tokens=None),
        dict(elapsed_ms=None),
        dict(billed_microunits=None),
        dict(status="indeterminate", score=None),
    ],
)
def test_query_recommendation_requires_complete_matched_evidence(change):
    rows = [replace(r, **change) for r in routing_observations()]
    report = summarise(rows)
    assert report["recommendations"]["triage"]["decision"] == "insufficient_evidence"
    assert not report["rows"][0]["eligible_for_advisory_routing"]


def selector_replay_data(count=100):
    calibration = routing_observations(count)
    calibration += [
        replace(r, model_id="larger", model="big", tier="large", returned_model="big")
        for r in calibration
    ]
    workers = [
        replace(
            r,
            case_id="fresh-" + r.case_id,
            input_sha256=f"{i % count + count:064x}",
            score=float(i != 0),
        )
        for i, r in enumerate(calibration)
    ]

    def choose(r, name, model):
        answer = json.dumps({"model_id": model})
        return replace(
            r,
            model_id=name,
            model=name,
            returned_model=name,
            response=answer,
            score=1.0,
            output_sha256=hashlib.sha256(answer.encode()).hexdigest(),
            tier="micro",
        )

    selectors = [
        choose(r, "router", "larger" if i == 0 else "small") for i, r in enumerate(workers[:count])
    ]
    selectors.extend(choose(r, "wasteful", "larger") for r in workers[:count])
    return calibration, workers, selectors


def test_query_selectors_score_fresh_answers_and_routing_overhead():
    calibration, workers, selectors = selector_replay_data()
    result = benchmark_query_selectors(calibration, workers, selectors, difficulty="standard")
    assert result["recommendation"]["model_id"] == "router"
    assert result["fixed_correct"] == {"small": 99, "larger": 100}
    assert result["oracle_correct"] == 100
    good, wasteful = result["selectors"]
    assert good["smallest_correct"] == good["correct"] == wasteful["correct"] == 100
    assert wasteful["smallest_correct"] == 1
    assert good["elapsed_ms"] == 4000 and good["tokens"] == 2600
    assert not result["automatically_promoted"]
    strict = benchmark_query_selectors(calibration, workers, selectors, difficulty="simple")
    assert strict["decision"] == "insufficient_evidence"


@pytest.mark.parametrize(
    "change", ["reused", "unpaired", "duplicate", "tampered", "stale", "incomplete"]
)
def test_selector_replay_refuses_incomplete_or_mismatched_records(change):
    calibration, workers, selectors = selector_replay_data()
    if change == "reused":
        workers[0] = replace(workers[0], input_sha256=calibration[0].input_sha256)
    if change == "unpaired":
        workers.pop()
    if change == "duplicate":
        selectors.append(selectors[0])
    if change == "tampered":
        selectors[0] = replace(selectors[0], response='{"model_id":"small"}')
    if change == "stale":
        workers[0] = replace(workers[0], revision="another")
    if change == "incomplete":
        selectors.pop()
    with pytest.raises(InvalidInputError):
        benchmark_query_selectors(calibration, workers, selectors, difficulty="standard")


def test_bad_selector_output_is_charged_and_scored_as_failure():
    calibration, workers, selectors = selector_replay_data()
    output = '{"model_id":"larger","model_id":"small"}'
    selectors[0] = replace(
        selectors[0], response=output, output_sha256=hashlib.sha256(output.encode()).hexdigest()
    )
    result = benchmark_query_selectors(calibration, workers, selectors, difficulty="standard")
    router = result["selectors"][0]
    assert router["invalid"] == 1 and router["correct"] == 99 and router["elapsed_ms"] == 3980
    assert result["decision"] == "insufficient_evidence"


def test_judge_order_flip_and_symmetric_accuracy() -> None:
    forward = judge_case("example", "2+2", "4", "5", reference_winner="A")
    reverse = judge_case("example", "2+2", "4", "5", reference_winner="A", reverse=True)
    assert forward.expected == {"choice": "A"}
    assert reverse.expected == {"choice": "B"}

    def winner(_m, p):
        return Generation('{"choice":"B"}' if "Candidate A: 5" in p.user else '{"choice":"A"}', 2)

    rows = [
        observe_case(model=target(), case=c, variant="generic", trial=1, generate=winner)
        for c in (forward, reverse)
    ]
    assert all(r.score == 1 for r in rows)
    assert judge_agreement(rows)["pairs"][0]["symmetric_reference_accuracy"] == 1
    # A judge that always selects A fails the reverse presentation.
    biased = [
        observe_case(
            model=target(),
            case=c,
            variant="generic",
            trial=1,
            generate=lambda _m, _p: Generation('{"choice":"A"}', 2),
        )
        for c in (forward, reverse)
    ]
    assert judge_agreement(biased)["pairs"][0]["symmetric_reference_accuracy"] == 0


def test_history_compares_matching_suite_and_never_autopromotes() -> None:
    row = {
        "role": "triage",
        "model_id": "tiny",
        "variant": "generic",
        "completed": 12,
        "indeterminate": 0,
        "accuracy": 1.0,
    }
    reports = [
        {"suite_sha256": "a" * 64, "run_id": "old", "summary": {"rows": [row]}},
        {
            "suite_sha256": "a" * 64,
            "run_id": "new",
            "summary": {"rows": [{**row, "accuracy": 0.7}]},
        },
    ]
    result = monitor_history(reports)
    assert result["automatic_changes"] == 0
    assert result["alerts"][0]["decision"] == "investigate_regression"
    reports[1]["suite_sha256"] = "b" * 64
    assert monitor_history(reports)["alerts"] == []


def test_workflow_assumption_monitor_requires_evidence_and_repeated_events() -> None:
    raw = {
        "kind": "assumption",
        "identity": "source-demand",
        "case_id": "case1",
        "status": "passed",
        "source_digest": "a" * 64,
        "observed_at": "2026-10-20T12:00:00Z",
    }
    records = [
        HealthEvent.from_dict(
            {
                **raw,
                "observed_at": f"2026-10-{i:02}T12:00:00Z",
                "status": "passed" if i <= 12 else "failed",
            }
        )
        for i in range(1, 25)
    ]
    result = review_health_events(records)
    assert result["alerts"][0]["condition"] == "quality_regression"
    assert result["automatic_workflow_changes"] == 0
    assert result["snapshots"][0]["receipt_qualified"] is False
    with pytest.raises(InvalidInputError):
        HealthEvent.from_dict({**raw, "source_digest": "short"})


def test_bundled_suite_is_typed_and_includes_graph_roles() -> None:
    source = Path(__file__).resolve().parents[2] / "examples/agentic-benchmark/role-suite.json"
    suite = RoleSuite.from_dict(json.loads(source.read_text()))
    assert {"triage", "planning", "evidence", "coding", "steering", "critique", "judge"} <= {
        c.role for c in suite.cases
    }
    assert all(c.split == "holdout" for c in suite.cases)


def test_structural_hypothesis_fixture_is_not_evidence_of_correctness() -> None:
    role_case = RoleCase(
        "hypothesis",
        "hypothesis",
        "Propose an investigable claim.",
        "json_shape",
        {"hypotheses": [{"hypothesis": "text", "assumptions": "list", "questions": "list"}]},
    )
    assert (
        rubric_score(
            role_case,
            json.dumps(
                {
                    "hypotheses": [
                        {"hypothesis": "Could be wrong", "assumptions": [], "questions": []}
                    ]
                }
            ),
        )
        == 1
    )
    assert rubric_score(role_case, json.dumps({"hypotheses": [{"hypothesis": 5}]})) == 0


def test_routing_requires_paired_tasks_across_models() -> None:
    first = observe_case(
        model=target(),
        case=case(),
        variant="generic",
        trial=1,
        generate=lambda _m, _p: Generation('{"route":"local"}', 10),
    )
    other = replace(first, model_id="other-model", tier="micro")
    rows = [replace(first, trial=i, case_id=f"c{i}") for i in range(12)]
    rows += [replace(other, trial=i, case_id=f"different{i}") for i in range(12)]
    report = summarise(rows)
    assert report["recommendations"]["triage"]["decision"] == "unpaired_evidence"


def test_monitor_keeps_model_revisions_and_task_cohorts_separate() -> None:
    baseline = {
        "role": "coding",
        "model_id": "small",
        "variant": "family",
        "completed": 12,
        "indeterminate": 0,
        "accuracy": 1.0,
        "revision": "sha-1",
        "case_trials": [["a", i] for i in range(12)],
    }
    history = [
        {"suite_sha256": "f" * 64, "run_id": "r1", "summary": {"rows": [baseline]}},
        {
            "suite_sha256": "f" * 64,
            "run_id": "r2",
            "summary": {"rows": [{**baseline, "revision": "sha-2", "accuracy": 0.5}]},
        },
        {
            "suite_sha256": "f" * 64,
            "run_id": "r3",
            "summary": {
                "rows": [
                    {**baseline, "case_trials": [["b", i] for i in range(12)], "accuracy": 0.5}
                ]
            },
        },
    ]
    assert monitor_history(history)["alerts"] == []


def test_health_monitor_rejects_invalid_timestamp_types_without_crashing() -> None:
    raw = {
        "kind": "workflow",
        "identity": "keywordmoves",
        "case_id": "stage",
        "status": "passed",
        "source_digest": "a" * 64,
        "observed_at": 20261025,
    }
    with pytest.raises(InvalidInputError):
        HealthEvent.from_dict(raw)
