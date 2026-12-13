"""A08 offline comparison through Home submission, coding loop and saved inspections."""

import json
from dataclasses import asdict, replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4, uuid5

import httpx
import pytest

from potbot.controller import coding_loop, home_coding
from potbot.domain.coding_actions import MAX_TURNS, PROFILE, TOOLS_SHA
from potbot.domain.coding_trial import Arm, Step
from potbot.domain.errors import InvalidInputError, RevisionConflictError, StateMismatchError
from potbot.domain.model_routing import RoutingStage
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment
from potbot.evaluation.agentic_ollama_process import OllamaProcessMemory, ProcessSnapshot
from potbot.evaluation.coding_comparison import Case, Peaks, Plan, Recommendation, Verdict, compare
from potbot.models import coding_agent
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers.contracts import ProviderAPIError


def deployment(pin):
    sample = capture_ollama_deployment(
        "sha256:" + pin,
        dict(total_duration=50, load_duration=5, prompt_eval_duration=10, eval_duration=30),
        dict(size=500, size_vram=0, context_length=8192),
    )
    return sample.to_dict()


def grade(task, diff):
    return Verdict("private-v1", task, content_hash(diff), "+x=2" in diff)


def setup_plan(n=1, protected=True):
    ctx = SimpleNamespace(workspace_id=uuid4(), principal_id=uuid4())
    requests = [
        dict(
            repository=str(uuid4()),
            revision="d" * 40,
            tracked=False,
            digest=content_hash(i),
            goal="Fix x",
            acceptance="Pass checks",
            checks=["unittest"],
        )
        for i in range(n)
    ]
    a = Arm("one", "a" * 64, Step(("repo_state", "read_files")), Step(("apply_patch",)))
    b = Arm("two", "b" * 64, Step(("repo_state",), False), Step(("apply_patch",), False))
    policy = HostedPolicy(
        False,
        tuple(
            RateRule("ollama", x.model, 0, 0, ("coding",), ollama_manifest_sha256=x.pin)
            for x in (a, b)
        ),
    )
    home = home_coding.HomeCoding(None, policy)
    plan = Plan(
        a,
        b,
        tuple(Case.freeze(r, protected=protected) for r in requests),
        policy.fingerprint,
        "private-v1",
        ctx.workspace_id,
        ctx.principal_id,
    )
    return ctx, home, plan, requests


def test_ordinary_submission_and_controller(monkeypatch):
    ctx, home, plan, requests = setup_plan()
    request = requests[0]
    case = plan.cases[0]
    rows = {}
    prompts = []
    monkeypatch.setattr(home, "_row", lambda c, run, optional=False: rows.get(run, {}))
    monkeypatch.setattr(
        home, "preflight", lambda *a: dict(request, editable=["demo.py"], sandbox="s")
    )
    tasks = SimpleNamespace(
        submit=lambda *a: dict(task_id=str(uuid4()), current_contract={"id": str(uuid4())}),
        transition=lambda *a, **kw: None,
    )
    monkeypatch.setattr(home_coding, "TaskService", lambda db: tasks)
    monkeypatch.setattr(home, "events", lambda *a: [])
    monkeypatch.setattr(home.jobs, "inspect", lambda c, job: dict(id=str(job), state="succeeded"))
    monkeypatch.setattr(coding_loop, "text_files", lambda snap: {"demo.py": "x=0\n"})
    monkeypatch.setattr(
        coding_loop,
        "BudgetLedger",
        lambda db: SimpleNamespace(reserve=lambda *a: dict(id=uuid4()), settle=lambda *a: None),
    )

    def generate(policy, b, prompt, cancelled):
        assert "private-v1" not in prompt and "protected" not in prompt
        prompts.append(json.loads(prompt))
        action = (
            {"tool": "repo_state"}
            if len(prompts) % 2
            else dict(
                tool="apply_patch",
                path="demo.py",
                old="x=0",
                new="x=1" if b["model"] == "one" else "x=2",
            )
        )
        return json.dumps(action), dict(
            model=b["model"],
            manifest=b["pin"],
            profile=PROFILE,
            tools=TOOLS_SHA,
            prompt=content_hash(prompt),
            deployment=deployment(b["pin"]),
            preloaded=len(prompts) % 2 == 0,
            reason="stop",
            input_tokens=7,
            output_tokens=2,
            inference_ms=5,
            money_microunits=0,
        )

    monkeypatch.setattr(coding_loop, "generate", generate)

    def enqueue(c, run, episode, contract, b, *args):
        state = {}
        lease = SimpleNamespace(
            input={"run": str(run)},
            job_id=uuid4(),
            episode_id=episode,
            contract_revision_id=contract,
        )
        snapshot = SimpleNamespace(
            content_digest=b["digest"], manifest={"commit_id": b["revision"]}
        )
        sandbox = SimpleNamespace(
            confirm=lambda: None,
            capture=lambda tracked: (snapshot, []),
            verify=lambda snap, changes, diff, checks: [
                dict(check="unittest", passed=bool(diff), exit=int(not diff))
            ],
        )
        jobs = SimpleNamespace(
            database=None, mark_dispatched=lambda *a: None, progress=lambda *a: None
        )
        loop = coding_loop.CodingLoop(
            jobs, c, lease, Event(), sandbox, home.policy, b, state, lambda *a: False, []
        )
        assert loop.run() == "review"
        rows[run] = dict(
            binding=b, checkpoint=state, sequence=1, job_id=lease.job_id, pause_requested=False
        )

    monkeypatch.setattr(home, "_enqueue", enqueue)

    def release(digest):
        return digest == plan.fingerprint()

    for arm in (plan.baseline, plan.candidate):
        run = plan.submit(home, ctx, case, request, arm, release=release)
        assert plan.submit(home, ctx, case, request, arm, release=release) == run
    assert len(prompts) == 4 and "history" in prompts[1] and "history" not in prompts[3]
    assert prompts[2]["available_actions"] == [{"tool": "repo_state"}]
    assert [x["tool"] for x in prompts[3]["available_actions"]] == ["apply_patch"]
    report = compare(plan, home, ctx, grade)
    pair = report["pairs"][0]
    assert pair["baseline"]["outcome"] == "rejected" and pair["candidate"]["outcome"] == "verified"
    assert pair["candidate"]["missing"] == ["ram_peak", "vram_peak"]
    summary = report["totals"]["candidate"]["deployment"]
    assert summary["turns"] == 2 and summary["missing"] == 0
    assert {(g["step"], g["preloaded"]) for g in summary["groups"]} == {
        ("initial", False),
        ("followup", True),
    }
    assert report["wins"] == 1 and not report["eligible"]
    assert report["totals"]["baseline"]["ram_peak"] is None
    assert report["totals"]["candidate"]["input_tokens"] == 14
    measured = compare(
        plan, home, ctx, grade, lambda *key: Peaks(content_hash(key), 100 * key[1], 0)
    )
    assert measured["totals"]["candidate"]["ram_peak"] == 200
    assert measured["totals"]["candidate"]["vram_peak"] == 0
    with pytest.raises(StateMismatchError):
        compare(plan, home, ctx, grade, lambda *key: Peaks("foreign", 100, 0))
    with pytest.raises(RevisionConflictError):
        home.start(ctx, dict(request, model=arm.model, run=str(run)))
    with pytest.raises(StateMismatchError):
        plan.submit(home, ctx, case, dict(request, goal="other"), arm)


@pytest.mark.parametrize("tools", [(), ("shell",), ("run_commands",), ("repo_state", "repo_state")])
def test_invalid_step(tools):
    with pytest.raises(InvalidInputError):
        Step(tools).packet(["unittest"])


def saved(monkeypatch, n=12, protected=True, limits=(), *, process=False):
    ctx, home, plan, requests = setup_plan(n, protected)
    plan = replace(
        plan,
        max_increase=limits,
        baseline=replace(plan.baseline, measure_process_memory=process),
        candidate=replace(plan.candidate, measure_process_memory=process),
    )
    rows = {}
    for case, request in zip(plan.cases, requests, strict=True):
        for arm in (plan.baseline, plan.candidate):
            run = plan.run_id(case, arm)
            profile = arm.packet(request["checks"])
            binding = dict(
                request,
                workspace=str(ctx.workspace_id),
                model=arm.model,
                pin=arm.pin,
                trial=profile,
                tools=TOOLS_SHA,
                profile=PROFILE,
            )
            usage = dict(
                step="initial",
                variant=content_hash(profile["initial"]),
                model=arm.model,
                manifest=arm.pin,
                tools=TOOLS_SHA,
                profile=PROFILE,
                prompt=content_hash(case.task),
                reason="stop",
                input_tokens=9,
                output_tokens=3,
                inference_ms=2,
                ram_peak=512,
                vram_peak=0,
                money_microunits=0,
            )
            usage.update(deployment=deployment(arm.pin), preloaded=True)
            usage["deployment_sha256"] = content_hash([str(run), 1, usage])
            result = dict(
                turn=1,
                diff="+x=2" if arm == plan.candidate else "+x=1",
                reports=[dict(check="unittest", passed=True, exit=0)],
                usage=[usage],
                elapsed_ms=15,
            )
            rows[run] = dict(
                id=str(run),
                job=str(uuid4()),
                binding=binding,
                jobState="succeeded",
                stage="review",
                result=result,
                error=None,
            )
    monkeypatch.setattr(home, "inspect", lambda c, run: rows[run])
    return ctx, home, plan, rows


def test_review_rechecks_evidence_and_rollback(monkeypatch):
    ctx, home, plan, rows = saved(monkeypatch)
    route = Recommendation(plan.fingerprint())
    options = dict(
        current=plan.baseline,
        home=home,
        context=ctx,
        grade=grade,
        approve=lambda digest: True,
        release=lambda digest: digest == plan.fingerprint(),
    )
    with pytest.raises(StateMismatchError):
        route.transition(plan, RoutingStage.PROMOTED, **options)
    with pytest.raises(StateMismatchError):
        route.transition(plan, RoutingStage.SHADOW, **dict(options, approve=lambda d: False))
    route = route.transition(plan, RoutingStage.SHADOW, **options)
    with pytest.raises(StateMismatchError):
        route.transition(plan, RoutingStage.CANARY, **dict(options, release=lambda d: False))
    row = next(iter(rows.values()))
    row["result"]["elapsed_ms"] += 1
    with pytest.raises(StateMismatchError):
        route.transition(plan, RoutingStage.CANARY, **options)
    row["result"]["elapsed_ms"] -= 1
    route = route.transition(plan, RoutingStage.CANARY, **options)
    assert route.preferred(plan) == plan.baseline
    route = route.transition(plan, RoutingStage.PROMOTED, **options)
    assert route.preferred(plan) == plan.candidate
    rows.clear()
    route = route.transition(
        plan, RoutingStage.ROLLED_BACK, **dict(options, current=plan.candidate)
    )
    assert route.preferred(plan) == plan.baseline


@pytest.mark.parametrize(
    "failure", ["missing", "pending", "crash", "development", "regression", "small", "no_gain"]
)
def test_insufficient_evidence(monkeypatch, failure):
    ctx, home, plan, rows = saved(
        monkeypatch, 1 if failure == "small" else 12, failure != "development"
    )
    row = rows[plan.run_id(plan.cases[0], plan.candidate)]
    if failure == "missing":
        usage = row["result"]["usage"][0]
        usage["ram_peak"] = None
        del usage["deployment_sha256"]
        usage["deployment_sha256"] = content_hash([row["id"], 1, usage])
    if failure == "pending":
        row["result"]["pending"] = {"key": "lost"}
    if failure == "crash":
        row.update(error="worker_lost", jobState="failed")
    if failure == "regression":
        row["result"]["diff"] = "+x=0"
        rows[plan.run_id(plan.cases[0], plan.baseline)]["result"]["diff"] = "+x=2"
    if failure == "no_gain":
        for r in rows.values():
            r["result"]["diff"] = "+x=2"
    report = compare(plan, home, ctx, grade)
    assert not report["eligible"]
    if failure == "regression":
        assert report["losses"] == 1
    if failure == "development":
        assert report["protected"] == 0 and report["interval95"] is None
    if failure == "crash":
        assert report["pairs"][0]["candidate"]["error"] == "worker_lost"


def test_stale_and_cross_split_evidence(monkeypatch):
    ctx, home, plan, rows = saved(monkeypatch, 1)
    case = plan.cases[0]
    with pytest.raises(StateMismatchError):
        replace(plan, cases=(case, replace(case, task="other", protected=False))).fingerprint()
    for name in ("task", "grader", "patch", "passed"):
        with pytest.raises(StateMismatchError):
            compare(
                plan, home, ctx, lambda t, d, key=name: replace(grade(t, d), **{key: "foreign"})
            )
    with pytest.raises(StateMismatchError):
        compare(replace(plan, policy="stale"), home, ctx, grade)
    row = next(iter(rows.values()))
    row["result"]["reports"][0]["passed"] = False
    with pytest.raises(StateMismatchError):
        compare(plan, home, ctx, grade)
    row["result"]["reports"][0]["passed"] = True
    row["result"]["usage"][0]["manifest"] = "0" * 64
    with pytest.raises(StateMismatchError):
        compare(plan, home, ctx, grade)


@pytest.mark.parametrize("release", [None, lambda d: False, lambda d: 1])
def test_protected_release_before_job(monkeypatch, release):
    ctx, home, plan, requests = setup_plan()
    monkeypatch.setattr(
        home, "start", lambda *a, **kw: pytest.fail("protected input reached worker")
    )
    with pytest.raises(StateMismatchError):
        plan.submit(home, ctx, plan.cases[0], requests[0], plan.baseline, release=release)


def process_sample():
    return OllamaProcessMemory("windows-peak-working-set/v1", "c" * 64, "d" * 64, "e" * 64, 123)


@pytest.mark.parametrize(
    "mode",
    [
        "cold",
        "warm",
        "partial",
        "changed",
        "gpu",
        "ordinary",
        "measured",
        "different_runner",
        "decreased",
        "unavailable",
        "cancelled",
    ],
)
def test_cpu_capture_uses_verified_residency(monkeypatch, mode):
    _, home, plan, _ = setup_plan()
    measure = mode in {"measured", "different_runner", "decreased", "unavailable", "cancelled"}
    arm = replace(plan.baseline, measure_process_memory=measure)
    binding = dict(model=arm.model, pin=arm.pin)
    if mode != "ordinary":
        binding["trial"] = arm.packet(["unittest"])
    paths = []
    generated = False

    def handle(request):
        nonlocal generated
        path = request.url.path
        paths.append(path)
        if path == "/api/chat":
            if not json.loads(request.content)["messages"]:
                return httpx.Response(
                    200, json=dict(model=arm.model, done=True, done_reason="load")
                )
            assert not generated
            generated = True
            return httpx.Response(
                200,
                json=dict(
                    model=arm.model,
                    done=True,
                    done_reason="stop",
                    eval_count=3,
                    prompt_eval_count=8,
                    message=dict(role="assistant", content="private reply"),
                    total_duration=50,
                    load_duration=5,
                    prompt_eval_duration=10,
                    eval_duration=True if mode == "partial" else 30,
                ),
            )
        assert path in ("/api/tags", "/api/ps")
        if path == "/api/ps" and mode == "cold" and len(paths) == 2:
            return httpx.Response(200, json={"models": []})
        row = dict(
            name=arm.model,
            digest="sha256:" + arm.pin,
            size_vram=0,
            size=500,
            context_length=8192,
            details="private metadata",
        )
        if generated and mode == "changed":
            row["digest"] = "b" * 64
        if generated and mode == "gpu":
            row["size_vram"] = 1
        return httpx.Response(200, json={"models": [row]})

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )

    probes = []
    process = process_sample()

    def snapshot(origin, *, with_runner):
        assert origin == coding_agent.OLLAMA_CPU_ORIGIN and with_runner
        assert paths[-1] == "/api/ps" and not generated
        probes.append("before")
        if mode == "unavailable":
            return None
        return ProcessSnapshot(
            process.method, process.listener_sha256, process.runner_sha256, "private path", 120
        )

    def finish(origin, pin, before):
        assert origin == coding_agent.OLLAMA_CPU_ORIGIN and pin == arm.pin
        assert before.model_path == "private path" and paths[-1] == "/api/ps" and generated
        probes.append("after")
        if mode == "different_runner":
            return replace(process, runner_sha256="f" * 64)
        if mode == "decreased":
            return replace(process, peak_rss_bytes=119)
        return process

    monkeypatch.setattr(coding_agent, "snapshot_ollama_process", snapshot)
    monkeypatch.setattr(coding_agent, "finish_ollama_process_memory", finish)

    def run():
        return coding_agent.generate(
            home.policy, binding, "private prompt", lambda: mode == "cancelled" and bool(probes)
        )

    if mode == "cancelled":
        with pytest.raises(ProviderAPIError) as err:
            run()
        assert not err.value.dispatched and not generated and probes == ["before"]
        return

    if mode in ("changed", "gpu"):
        with pytest.raises(ProviderAPIError) as err:
            run()
        assert err.value.dispatched and paths.count("/api/chat") == 1
        return
    _, usage = run()
    assert "private" not in json.dumps(usage)
    assert usage["ram_peak"] is None and usage["vram_peak"] is None
    assert paths == ["/api/tags", "/api/ps"] + (
        ["/api/chat", "/api/tags", "/api/ps"] if mode == "cold" else []
    ) + ["/api/chat", "/api/ps"]
    if mode == "ordinary":
        assert "deployment" not in usage and not probes
        return
    assert probes == (
        ["before"] if mode == "unavailable" else ["before", "after"] if measure else []
    )
    expected = deployment(arm.pin)
    if mode == "measured":
        expected.update(schema="potbot.ollama-deployment-sample/2", process_memory=asdict(process))
    if mode == "partial":
        expected["eval_duration_ns"] = None
    assert usage["deployment"] == expected
    assert usage["preloaded"] is (mode != "cold")


@pytest.mark.parametrize("change", ["turn", "run", "model", "gpu", "duration", "partial", "legacy"])
def test_deployment_is_scoped_to_each_turn(monkeypatch, change):
    ctx, home, plan, rows = saved(monkeypatch)
    row = next(iter(rows.values()))
    usage = row["result"]["usage"][0]
    sample = usage["deployment"]
    del usage["deployment_sha256"]
    if change == "model":
        sample["manifest_revision"] = "sha256:" + "b" * 64
    if change == "gpu":
        sample["loaded_model_vram_bytes"] = 300
    if change == "partial":
        sample["eval_duration_ns"] = None
    usage["deployment_sha256"] = content_hash(
        [str(uuid4()) if change == "run" else row["id"], 2 if change == "turn" else 1, usage]
    )
    if change == "duration":
        sample["total_duration_ns"] += 1
    if change == "legacy":
        for k in ("deployment", "deployment_sha256", "preloaded"):
            del usage[k]
    if change in ("legacy", "partial"):
        report = compare(plan, home, ctx, grade)
        assert not report["eligible"] and "deployment" in report["pairs"][0]["baseline"]["missing"]
        summary = report["totals"]["baseline"]["deployment"]
        assert summary["missing"] == int(change == "legacy")
        assert summary["groups"][0]["statistics"]["metrics"]["eval_duration_ns"]["reported"] == 11
    else:
        with pytest.raises(StateMismatchError):
            compare(plan, home, ctx, grade)


@pytest.mark.parametrize(
    "limits",
    [
        (("elapsed_ms", True),),
        (("elapsed_ms", -1),),
        (("typo", 1),),
        (("ram_peak", 1), ("ram_peak", 2)),
        (("ram_peak",),),
        [("ram_peak", 0)],
    ],
)
def test_invalid_resource_limits(limits):
    _, _, plan, _ = setup_plan()
    with pytest.raises(StateMismatchError):
        replace(plan, max_increase=limits).fingerprint()


def test_limits_frozen_before_submission(monkeypatch):
    limits = (("ram_peak", 0), ("elapsed_ms", 2))
    ctx, home, plan, rows = saved(monkeypatch, limits=limits)
    assert replace(plan, max_increase=limits[::-1]).fingerprint() == plan.fingerprint()
    original = replace(plan, max_increase=())
    assert original.run_id(plan.cases[0], plan.baseline) != plan.run_id(
        plan.cases[0], plan.baseline
    )
    assert (
        replace(plan, max_increase=(("elapsed_ms", 3), ("ram_peak", 0))).fingerprint()
        != plan.fingerprint()
    )
    first, second = [rows[plan.run_id(c, plan.candidate)]["result"] for c in plan.cases[:2]]
    first["elapsed_ms"] += 2
    second["elapsed_ms"] -= 3
    report = compare(plan, home, ctx, grade)
    assert report["eligible"] and report["max_increase"] == dict(limits)
    assert report["pairs"][1]["resources"]["delta"]["elapsed_ms"] == -3
    first["elapsed_ms"] += 1
    report = compare(plan, home, ctx, grade)
    assert report["totals"]["candidate"]["elapsed_ms"] == report["totals"]["baseline"]["elapsed_ms"]
    assert report["pairs"][0]["resources"]["exceeded"] == ["elapsed_ms"]
    assert not report["eligible"]
    with pytest.raises(StateMismatchError):
        Recommendation(plan.fingerprint()).transition(
            plan,
            RoutingStage.SHADOW,
            current=plan.baseline,
            home=home,
            context=ctx,
            grade=grade,
            release=lambda _: True,
            approve=lambda _: True,
        )


def test_paired_resource_aggregation(monkeypatch):
    ctx, home, plan, rows = saved(monkeypatch, 1, limits=(("ram_peak", 0), ("input_tokens", 8)))
    row = rows[plan.run_id(plan.cases[0], plan.candidate)]
    result = row["result"]
    follow = dict(
        result["usage"][0],
        step="followup",
        variant=content_hash(row["binding"]["trial"]["followup"]),
        ram_peak=600,
        output_tokens=None,
    )
    del follow["deployment_sha256"]
    follow["deployment_sha256"] = content_hash([row["id"], 2, follow])
    result["usage"].append(follow)
    result["turn"] = 2
    pair = compare(plan, home, ctx, grade)["pairs"][0]
    assert pair["resources"]["delta"] == dict(
        input_tokens=9,
        output_tokens=None,
        ram_peak=88,
        vram_peak=0,
        inference_ms=2,
        money_microunits=0,
        elapsed_ms=0,
    )
    assert pair["resources"]["exceeded"] == ["input_tokens", "ram_peak"]
    row["jobState"] = "failed"
    pair = compare(plan, home, ctx, grade)["pairs"][0]
    assert set(pair["resources"]["delta"].values()) == {None}
    assert not pair["resources"]["exceeded"]


def test_process_observation_frozen_for_both_arms():
    _, _, plan, _ = setup_plan()
    case = plan.cases[0]

    def original(arm):
        fields = asdict(arm)
        del fields["measure_process_memory"]
        return fields

    before = content_hash(
        [
            original(plan.baseline),
            original(plan.candidate),
            [asdict(case)],
            plan.policy,
            plan.grader,
            str(plan.workspace),
            str(plan.principal),
            PROFILE,
            TOOLS_SHA,
            MAX_TURNS,
        ]
    )
    assert plan.fingerprint() == before
    assert plan.run_id(case, plan.baseline) == uuid5(
        plan.workspace, content_hash([before, case.task, original(plan.baseline)])
    )
    assert "measure_process_memory" not in plan.baseline.packet(["unittest"])
    left = replace(plan.baseline, measure_process_memory=True)
    with pytest.raises(StateMismatchError):
        replace(plan, baseline=left).fingerprint()
    with pytest.raises(InvalidInputError):
        replace(left, measure_process_memory=1).packet(["unittest"])
    measured = replace(
        plan, baseline=left, candidate=replace(plan.candidate, measure_process_memory=True)
    )
    assert measured.run_id(case, left) != plan.run_id(case, plan.baseline)
    assert left.packet(["unittest"])["measure_process_memory"] is True


def sign_turn(row, turn, usage):
    usage.pop("deployment_sha256", None)
    usage["deployment_sha256"] = content_hash([row["id"], turn, usage])


def test_qualified_process_samples_do_not_replace_turn_peaks(monkeypatch):
    ctx, home, plan, rows = saved(monkeypatch, process=True)
    report = compare(plan, home, ctx, grade)
    assert report["pairs"][0]["baseline"]["missing"] == ["process_memory"]
    assert not report["eligible"]
    for row in rows.values():
        usage = row["result"]["usage"][0]
        usage["deployment"].update(
            schema="potbot.ollama-deployment-sample/2", process_memory=asdict(process_sample())
        )
        sign_turn(row, 1, usage)
    report = compare(plan, home, ctx, grade)
    assert report["eligible"]
    stats = report["totals"]["candidate"]["deployment"]["groups"][0]["statistics"]
    assert stats["process_memory"] == [
        dict(
            method=process_sample().method,
            reported=12,
            distinct_runners=1,
            maximum_observed_peak_rss_bytes=123,
        )
    ]
    assert report["totals"]["candidate"]["ram_peak"] == 512
    usage["ram_peak"] = None
    usage["vram_peak"] = None
    sign_turn(row, 1, usage)
    report = compare(plan, home, ctx, grade)
    assert not report["eligible"]
    assert report["pairs"][-1]["candidate"]["missing"] == ["ram_peak", "vram_peak"]
    usage["deployment"]["process_memory"]["peak_rss_bytes"] += 1
    with pytest.raises(StateMismatchError):
        compare(plan, home, ctx, grade)


def test_unrequested_runner_evidence_rejected(monkeypatch):
    ctx, home, plan, rows = saved(monkeypatch, 1)
    row = next(iter(rows.values()))
    usage = row["result"]["usage"][0]
    usage["deployment"].update(
        schema="potbot.ollama-deployment-sample/2", process_memory=asdict(process_sample())
    )
    sign_turn(row, 1, usage)
    with pytest.raises(StateMismatchError):
        compare(plan, home, ctx, grade)


@pytest.mark.parametrize(
    "change", ["none", "pending", "worker_lost", "succeeded", "short", "count", "bool"]
)
def test_exhausted_job_preserves_cost_only_at_the_turn_limit(monkeypatch, change):
    ctx, home, plan, rows = saved(monkeypatch, 1)
    row = rows[plan.run_id(plan.cases[0], plan.baseline)]
    row.update(stage="exhausted", jobState="failed", error="budget_exhausted")
    result = row["result"]
    result.update(turn=MAX_TURNS, diff="", reports=[])
    for turn in range(2, MAX_TURNS + 1):
        usage = dict(
            result["usage"][0],
            step="followup",
            variant=content_hash(row["binding"]["trial"]["followup"]),
        )
        sign_turn(row, turn, usage)
        result["usage"].append(usage)
    if change == "pending":
        result["pending"] = {"key": "unsettled"}
    if change == "worker_lost":
        row["error"] = "worker_lost"
    if change == "succeeded":
        row.update(jobState="succeeded", error=None)
    if change in ("short", "count", "bool"):
        result["turn"] = True if change == "bool" else MAX_TURNS - 1
        if change == "short":
            result["usage"].pop()
        with pytest.raises(StateMismatchError):
            compare(plan, home, ctx, grade)
        return

    def verified_only(task, diff):
        assert diff == "+x=2"
        return grade(task, diff)

    report = compare(plan, home, ctx, verified_only)
    pair = report["pairs"][0]
    if change == "none":
        assert pair["baseline"]["outcome"] == "exhausted"
        assert not pair["baseline"]["missing"]
        assert report["wins"] == 1 and report["interval95"] is not None
        assert pair["resources"]["delta"]["input_tokens"] == 9 * (1 - MAX_TURNS)
        assert report["totals"]["baseline"]["output_tokens"] == 3 * MAX_TURNS
    else:
        assert pair["baseline"]["outcome"] == "incomplete"
        assert set(pair["resources"]["delta"].values()) == {None}
        assert report["wins"] == 0 and report["interval95"] is None
