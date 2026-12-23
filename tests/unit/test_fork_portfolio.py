import json
import time
from dataclasses import replace
from threading import Barrier, current_thread

from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.fork_benchmark import ForkBenchmarkPlan, run_fork_benchmark
from potbot.evaluation.fork_portfolio import RosterMember, plan_portfolio, read_evidence
from potbot.evaluation.routing_probes import probe


def roster():
    a = ModelTarget(
        "a",
        "a",
        "loopback_openai",
        ("synthesis",),
        "a",
        base_url="http://127.0.0.1:8000/v1",
        max_output_tokens=32,
    )
    b = replace(a, id="b", model="b", revision="b")
    return tuple(RosterMember(x, ("reasoning", "adjudication")) for x in (a, b))


def test_screen_is_disjoint_and_portfolio_advances_only_actual_gain(tmp_path):
    members = roster()
    a, b = [m.target for m in members]
    p = ForkBenchmarkPlan("reasoning", "standard", (a, b, a), "screen")
    full = replace(p, split="qualification")
    assert set(dict(p.cases)).isdisjoint(dict(full.cases))
    lookup = {c.prompt: c for _, c in p.cases}
    miss = list(lookup)[:2]
    gates = {prompt: Barrier(2, timeout=5) for prompt in lookup}

    def generate(target, packet):
        joined = "candidate_answers" in packet.user
        question = lookup[json.loads(packet.user)["task"] if joined else packet.user]
        n = question.expected
        if not joined and (
            (target == a and question.prompt == miss[0])
            or (target == b and question.prompt == miss[1])
        ):
            n += 1
        if not joined and current_thread().name.startswith("ThreadPoolExecutor"):
            gates[question.prompt].wait()
        time.sleep(0.003)
        text = json.dumps({"answer": n}) if question.structured else str(n)
        return Generation(text, 3, 4, 1, 0, target.model, finish_reason="stop")

    report = run_fork_benchmark(p, tmp_path / "screen", generate)
    assert report["screen_scores"]["joined"] == 12
    assert report["qualification"] is None
    assert not report["meets_probe_target"]
    ev = read_evidence(tmp_path / "screen")
    assert ev.complete
    portfolio = plan_portfolio(members, [ev], roles=("reasoning",), levels=("standard",))
    recommendation = portfolio["next_plans"][0]
    assert recommendation["reason"] == "confirmed_screen_gain"
    assert recommendation["plan"]["split"] == "qualification"
    assert portfolio["qualified_probe_groups"] == 0
    # Changing the summary is not treated as new evidence.
    (tmp_path / "screen" / "report.json").write_text('{"meets_probe_target":true}')
    assert not read_evidence(tmp_path / "screen").report["meets_probe_target"]


def test_screen_initial_coverage_and_separate_adjudication_grant():
    a, b = roster()
    r = plan_portfolio(
        [a, replace(b, specializations=("reasoning",))],
        [],
        roles=("reasoning",),
        levels=("standard",),
    )
    assert r["groups"][0]["available_adjudicators"] == 1
    assert r["next_plans"][0]["plan"]["targets"][2]["model"] == "a"
    r = plan_portfolio(
        [replace(a, specializations=("reasoning",)), replace(b, specializations=("reasoning",))],
        [],
        roles=("reasoning",),
        levels=("standard",),
    )
    assert not r["next_plans"]


def test_adjudication_benchmark_requires_correct_answer_not_winner():
    for level in ("simple", "standard", "complex"):
        cases = [probe("adjudication", level, i) for i in range(4)]
        for i, case in enumerate(cases):
            packet = json.loads(case.prompt[case.prompt.index('{"task"') :])
            supplied = [x["answer"] for x in packet["candidate_answers"].values()]
            assert (case.expected in supplied) == (i < 2)
            assert case.accepts(json.dumps({"answer": case.expected}))
            assert not case.accepts('{"choice":"left"}')


def test_portfolio_can_propose_ten_branches_without_exhaustive_matrix():
    a, _ = roster()
    members = [
        replace(a, target=replace(a.target, id=f"m{i}", model=f"m{i}", revision=f"rev{i}"))
        for i in range(10)
    ]
    portfolio = plan_portfolio(
        members, [], roles=("reasoning",), levels=("standard",), max_branches=10
    )
    plan = portfolio["next_plans"][0]["plan"]
    assert len(plan["targets"]) == 11
    assert len({t["model"] for t in plan["targets"][:-1]}) == 10
