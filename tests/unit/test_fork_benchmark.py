import json
import time
from dataclasses import replace
from threading import Barrier, current_thread

import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.fork_benchmark import ForkBenchmarkPlan, run_fork_benchmark


def plan():
    a = ModelTarget(
        "a",
        "a",
        "loopback_openai",
        ("synthesis",),
        "a-revision",
        base_url="http://127.0.0.1:8000/v1",
        max_output_tokens=32,
    )
    b = replace(a, id="b", model="b", revision="b-revision")
    j = replace(a, id="j", model="j", revision="j-revision")
    return ForkBenchmarkPlan("reasoning", "complex", (a, b, j))


def test_matched_real_overlap_full_horizon_resume(tmp_path):
    p = plan()
    cases = {case.prompt: case for _, case in p.cases}
    miss_a, miss_b, miss_j = list(cases)[:3]
    calls = []
    gates = {prompt: Barrier(2, timeout=5) for prompt in cases}

    def generate(target, packet):
        joined = "candidate_answers" in packet.user
        prompt = json.loads(packet.user)["task"] if joined else packet.user
        question = cases[prompt]
        calls.append((target.id, prompt, joined))
        if not joined and current_thread().name.startswith("ThreadPoolExecutor"):
            gates[prompt].wait()
        time.sleep(0.003)
        answer = question.expected
        if not joined and (
            (target.id == "a" and prompt == miss_a)
            or (target.id == "b" and prompt == miss_b)
            or (target.id == "j" and prompt == miss_j)
        ):
            answer += 1
        text = json.dumps({"answer": answer}) if question.structured else str(answer)
        return Generation(text, 3, 3, 1, 0, target.model, finish_reason="stop")

    report = run_fork_benchmark(p, tmp_path, generate, max_new_cases=2)
    assert len(calls) == 8
    assert not report["meets_probe_target"]
    report = run_fork_benchmark(p, tmp_path, generate)
    assert len(calls) == 53 * 4
    assert len(set(calls)) == len(calls)
    assert report["qualification"]["joined"] == 53
    assert report["meets_probe_target"]
    assert not report["live_graph_qualified"]
    assert all(r["branches_overlapped"] for r in report["grades"])
    run_fork_benchmark(p, tmp_path, generate)
    assert len(calls) == 53 * 4
    with pytest.raises(StateMismatchError):
        run_fork_benchmark(replace(p, role="coding"), tmp_path, generate)


def test_uncertain_call_never_resubmitted(tmp_path):
    p = plan()
    calls = []

    def generate(t, packet):
        calls.append((t.id, packet.user))
        time.sleep(0.002)
        if t.id == "a":
            raise TimeoutError
        return Generation("1", 3, 3, 1, 0, t.model, finish_reason="stop")

    report = run_fork_benchmark(p, tmp_path, generate)
    assert len(calls) == 2
    assert len(report["held_cases"]) == 1
    assert report["remaining"] == 52
    run_fork_benchmark(p, tmp_path, generate, max_new_cases=1)
    assert len(set(calls)) == 4


def test_aliases_are_not_independent_branches():
    p = plan()
    with pytest.raises(InvalidInputError):
        replace(p, targets=(p.targets[0], replace(p.targets[0], id="alias"), p.targets[2]))


def test_loopback_transport_proves_finished_reply_and_cli_status(tmp_path, capsys):
    from dataclasses import asdict

    import httpx

    from potbot.evaluation.agentic_model_transport import BenchmarkTransport
    from potbot.evaluation.fork_benchmark import main

    p = plan()
    calls = []

    def handle(request):
        assert request.url.host == "127.0.0.1"
        body = json.loads(request.content)
        calls.append(body)
        time.sleep(0.003)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [
                    {"finish_reason": "stop", "message": {"role": "assistant", "content": "1"}}
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 1},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        report = run_fork_benchmark(
            p,
            tmp_path / "run",
            BenchmarkTransport(http_client=client).request,
            max_new_cases=1,
            execution_pin="policy-hash",
        )
    assert len(calls) == 4
    assert report["observed_usage"]["joined"]["tokens"] == 9
    assert all(r["all_receipts_confirmed"] for r in report["grades"])
    assert json.loads(calls[-1]["messages"][1]["content"])["candidate_answers"] == {
        "left": "1",
        "right": "1",
    }
    with pytest.raises(StateMismatchError):
        run_fork_benchmark(
            p, tmp_path / "run", lambda *_: pytest.fail("called"), execution_pin="different"
        )
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(asdict(p)))
    assert main(["--plan", str(plan_path), "--output", str(tmp_path / "run"), "--status-only"]) == 0
    assert json.loads(capsys.readouterr().out)["remaining"] == 52


def test_ten_way_benchmark_records_every_solo_and_true_overlap(tmp_path):
    base = plan()
    targets = tuple(
        replace(base.targets[0], id=f"model{i}", model=f"model{i}", revision=f"rev{i}")
        for i in range(10)
    )
    p = replace(base, targets=(*targets, targets[0]), split="screen")
    cases = {case.prompt: case for _, case in p.cases}
    calls = []
    gates = {prompt: Barrier(10, timeout=5) for prompt in cases}

    def generate(target, packet):
        joined = "candidate_answers" in packet.user
        prompt = json.loads(packet.user)["task"] if joined else packet.user
        if joined:
            assert len(json.loads(packet.user)["candidate_answers"]) == 10
        case = cases[prompt]
        calls.append(target.model)
        if not joined and current_thread().name.startswith("ThreadPoolExecutor"):
            gates[prompt].wait()
        time.sleep(0.005)
        answer = (
            case.expected
            if joined
            else case.expected + (int(target.model.removeprefix("model")) % 2)
        )
        text = json.dumps({"answer": answer}) if case.structured else str(answer)
        return Generation(text, 5, 4, 1, 0, target.model, finish_reason="stop")

    report = run_fork_benchmark(p, tmp_path, generate, max_new_cases=2)
    assert len(calls) == 24
    assert all(len(g["extra"]) == 8 and g["branches_overlapped"] for g in report["grades"])
    assert report["screen_scores"]["branch_10"] == 0
    assert report["screen_scores"]["joined"] == 2
    run_fork_benchmark(p, tmp_path, generate, max_new_cases=1)
    assert len(calls) == 36


def test_each_branch_can_use_different_frozen_io_profile(tmp_path):
    base = plan()
    a = replace(base.targets[0], id="q", model="Qwen2.5-Coder-0.5B-Instruct")
    b = replace(base.targets[1], id="l", model="LFM2.5-350M")
    p = replace(
        base,
        targets=(a, b, a),
        io_profiles=("qwen2-coder-native-v1", "lfm25-schema-v1", "qwen2-coder-native-v1"),
        split="screen",
    )
    assert p.recipe.digest != replace(p, io_profiles=()).recipe.digest
    assert p.recipe.left.io_profile == "qwen2-coder-native-v1"
    case = p.cases[0][1]
    gate = Barrier(2, timeout=5)

    def generate(target, packet):
        joined = '"candidate_answers"' in packet.user
        if joined:
            task, _ = json.JSONDecoder().raw_decode(packet.user)
            assert task["candidate_answers"] == {
                "left": str(case.expected),
                "right": str(case.expected),
            }
            text = str(case.expected)
        elif target == b:
            assert "additionalProperties" in packet.system
            text = json.dumps({"answer": case.expected})
        else:
            text = str(case.expected) + ".0"
        if not joined and current_thread().name.startswith("ThreadPoolExecutor"):
            gate.wait()
        return Generation(text, 3, 5, 1, 0, target.model, finish_reason="stop")

    report = run_fork_benchmark(p, tmp_path, generate, max_new_cases=1)
    assert report["screen_scores"]["joined"] == 1
    assert report["screen_scores"]["left"] == report["screen_scores"]["right"] == 1
    assert report["raw_scores"]["left"] == report["raw_scores"]["right"] == 0
    assert report["io_profiles"] == list(p.profiles)
    from potbot.evaluation.fork_portfolio import read_evidence

    assert read_evidence(tmp_path).plan.recipe.digest == p.recipe.digest
