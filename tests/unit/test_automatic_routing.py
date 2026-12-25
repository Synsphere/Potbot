"""Exercise automatic discovery, durable evidence and actual Auto entry points offline."""

from __future__ import annotations

import json
import time
from contextlib import nullcontext
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from potbot.api.automatic_routing import AutomaticRouting
from potbot.api.openai_compat import CompatibilityError, OpenAICompatibility, parse_chat
from potbot.controller.home_coding import HomeCoding
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.evaluation import routing_resources as resources
from potbot.evaluation.routing_discovery import local_candidates
from potbot.evaluation.routing_evidence import Candidate, Evidence, Grade, Score, Settings
from potbot.evaluation.routing_probes import LEVELS, ROLES, difficulty, probe, sample_size
from potbot.evaluation.routing_resources import MIB
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers import ProviderAPIError
from potbot.models.providers.protocols import StreamDecoder

PIN = "a" * 64
FLASH = "gemini-3.1-flash-lite"
ACTOR = WorkspaceContext(uuid4(), uuid4())
TINY = Candidate("ollama", "tiny:latest", PIN, ROLES, 800_000_000, 512000000)
BIG = replace(
    TINY, name="large:latest", revision="b" * 64, parameters=9_000_000_000, size=6_000_000_000
)
HOSTED = RateRule("gemini", FLASH, 0, 0, ("reasoning",))
LOCAL = RateRule("ollama", TINY.name, 0, 0, ROLES, None, PIN)
POLICY = HostedPolicy(
    True, (HOSTED, LOCAL, replace(LOCAL, model=BIG.name, ollama_manifest_sha256=BIG.revision))
)
SMALL = {
    "targets": dict.fromkeys(LEVELS, 60),
    "confirmed_free": {"gemini": "test-project-confirmed"},
}


def tag(model):
    return dict(
        name=model.name,
        digest="sha256:" + model.revision,
        size=model.size,
        size_vram=0,
        details={"parameter_size": f"{model.parameters / 1e9}B"},
    )


def correct(q):
    return json.dumps(q.structured) if q.structured is not None else str(q.expected)


class Fixture:
    key = "private-credential-fixture"
    connected = False
    idle = True

    def __init__(self):
        self.ledger = "{}"
        self.tags = []
        self.calls = []
        self.prompts = []
        self.answers = {
            probe(role, level, i).prompt: correct(probe(role, level, i))
            for role in ROLES
            for level in LEVELS
            for i in range(12)
        }
        self.finish = "STOP"
        self.identity = FLASH

    def configured(self, provider):
        return self.connected and provider == "gemini"

    def resolve(self, ref):
        assert self.connected and ref == "secret://providers/gemini"
        return self.key

    def transaction(self, context):
        assert context == ACTOR
        return nullcontext(self)

    def execute(self, query, args):
        if "automatic_routing_state" in query:
            assert args[-2:] == (ACTOR.workspace_id, ACTOR.principal_id)
            if query.startswith("INSERT"):
                assert "ON CONFLICT" in query
            elif query.startswith("SELECT"):
                assert "FOR UPDATE" in query
                return SimpleNamespace(fetchone=lambda: {"ledger": json.loads(self.ledger)})
            else:
                assert query.startswith("UPDATE")
                self.ledger = args[0]
            return SimpleNamespace(rowcount=1)
        assert "jobs" in query and args == (ACTOR.workspace_id,) * 3
        return SimpleNamespace(fetchone=lambda: {"idle": self.idle})

    def handle(self, request):
        path = request.url.path
        self.calls.append(path)
        if request.url.host == "127.0.0.1":
            assert request.url.port == 11438
            if path in ("/api/tags", "/api/ps"):
                return httpx.Response(200, json={"models": self.tags})
            assert path == "/api/chat"
            body = json.loads(request.content)
            assert body["options"]["num_gpu"] == 0
            prompt = body["messages"][-1]["content"]
            self.prompts.append((body["model"], prompt))
            return httpx.Response(
                200,
                json=dict(
                    model=body["model"],
                    done=True,
                    done_reason="stop",
                    eval_count=2,
                    prompt_eval_count=11,
                    message={
                        "role": "assistant",
                        "content": self.answers.get(prompt, "local reply"),
                    },
                ),
            )
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == self.key
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/" + name,
                            "supportedGenerationMethods": ["generateContent"],
                        }
                        for name in [FLASH, "unauthorized-model"]
                    ]
                },
            )
        body = json.loads(request.content)
        prompt = body["contents"][0]["parts"][0]["text"]
        if "JSON object" in prompt:
            assert body["generationConfig"]["responseMimeType"] == "application/json"
            assert "responseJsonSchema" not in body["generationConfig"]
        else:
            assert body["generationConfig"]["responseJsonSchema"] == {
                "type": "integer",
                "minimum": 0,
                "maximum": 256,
            }
        self.prompts.append((FLASH, prompt))
        value = {
            "modelVersion": self.identity,
            "candidates": [
                {
                    "content": {"parts": [{"text": self.answers[prompt]}]},
                    "finishReason": self.finish,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 9,
                "candidatesTokenCount": 1,
                "totalTokenCount": 10,
            },
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="data: " + json.dumps(value) + "\n\n",
        )


@pytest.fixture
def rig(tmp_path, monkeypatch):
    service = Fixture()
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 16384 * MIB)
    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(service.handle))
    )

    def start(options=SMALL, policy=POLICY):
        f = tmp_path / "providers.json"
        f.write_text(json.dumps(policy.to_dict()))
        (tmp_path / "automatic-routing.json").write_text(json.dumps(options))
        directory = HostedModelDirectory(service, policy, service)
        return AutomaticRouting(directory, ACTOR, f)

    return service, start


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(("level", "target"), tuple(zip(LEVELS, (99, 95, 90), strict=True)))
def test_frozen_probes_are_distinct_and_require_enough_evidence(role, level, target):
    size = sample_size(target)
    questions = [probe(role, level, i) for i in range(size)]
    assert len({q.prompt for q in questions}) == size
    assert all(0 <= q.expected <= 256 and q.accepts(correct(q)) for q in questions)
    assert not any(q.accepts(correct(q) + " extra") for q in questions)
    assert Score(TINY, role, level, target, 1, 0).status == "pending"
    assert Score(TINY, role, level, target, size, size - 1).status == "qualified"
    assert Score(TINY, role, level, target, size, size - 2).status == "below_target"
    assert Score(TINY, role, level, target, 4, 4).status == "pending"
    assert Score(TINY, role, level, target, size, size).status == "qualified"
    assert Score(TINY, role, level, target, size, 0).status == "below_target"
    assert Score(TINY, role, level, 100).status == "unattainable_target"


def test_query_and_cost_order():
    assert [
        difficulty(q) for q in ["Count lines", "Read and verify", "Compare A and B then verify"]
    ] == list(LEVELS)
    slow = Score(TINY, "coding", "simple", 60, 12, 12, 200, 1200)
    assert slow.rank() < replace(slow, model=BIG, tokens=10).rank()
    assert slow.rank() < replace(slow, model=replace(TINY, parameters=None)).rank()
    assert slow.rank() < replace(slow, model=replace(TINY, provider="gemini")).rank()
    assert replace(slow, tokens=100).rank() < slow.rank()


def test_unsafe_duplicate_and_remote_models_do_not_enter_the_local_pool():
    rows = [tag(BIG), tag(BIG), tag(TINY)]
    for name in ("text-embedding", "foo:cloud", "foo:12b-cloud", "../bad"):
        rows.append({**tag(TINY), "name": name})
    rows.extend(
        [
            {**tag(TINY), "name": "remote", "remote_host": "external"},
            {**tag(TINY), "name": "bad", "digest": "bad"},
        ]
    )
    assert local_candidates(rows, POLICY) == [TINY]
    changed = replace(TINY, revision="c" * 64)
    assert local_candidates([tag(changed)], POLICY) == [replace(changed, granted=False)]


def test_background_qualification_reorders_auto_and_resumes_without_duplicates(
    rig, tmp_path, monkeypatch
):
    notices = []
    monkeypatch.setattr("potbot.api.automatic_routing.notify_event", notices.append)
    service, start = rig
    auto = start()
    assert not auto.step() and not service.prompts
    service.tags = [tag(BIG), tag(TINY)]
    auto.scanned = 0
    service.idle = False
    assert not auto.step() and not service.prompts
    service.idle = True
    assert auto.step() and len(service.prompts) == 1
    assert not auto.select(ACTOR, "reasoning", "Hello")
    auto = start()
    for _ in range(143):
        assert auto.step()
    assert not auto.step()
    assert len(set(service.prompts)) == len(service.prompts) == 144
    assert auto.select(ACTOR, "coding", "Compare and verify") == [TINY, BIG]
    assert auto.select(ACTOR, "reasoning", "Hello") == [TINY, BIG]
    status = auto.catalog(ACTOR)["automatic_routing"]
    assert len(status["results"]) == 12 and all(
        s["status"] == "qualified" for s in status["results"]
    )
    assert not start().step()
    # Twelve route decisions from 144 probes, with no replay on restart.
    assert notices == ["routing.qualified"] * 12
    assert service.key.encode() not in service.ledger.encode()
    assert b"decimal integer" not in service.ledger.encode()
    with pytest.raises(ScopeDeniedError):
        auto.select(WorkspaceContext(uuid4(), ACTOR.principal_id), "coding", "Hello")
    service.tags = [tag(replace(TINY, revision="d" * 64)), tag(BIG)]
    auto.scanned = 0
    assert auto.step()
    assert auto.select(ACTOR, "reasoning", "Hello") == [BIG]
    service.tags = []
    auto.scanned = 0
    assert not auto.step() and not auto.select(ACTOR, "reasoning", "Hello")


def test_ungranted_local_is_benchmarked_without_changing_authority(rig):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start(policy=HostedPolicy())
    assert auto.step()
    assert not auto.scores[0].model.granted
    assert auto.directory.policy.rules == ()
    assert len(service.prompts) == 1 and auto.scores[0].passed == 1
    auto.scores = [replace(auto.scores[0], total=12, passed=12)]
    assert not auto.select(ACTOR, "reasoning", "Hello")


def test_newly_connected_hosted_model_and_key_replacement(rig):
    service, start = rig
    auto = start()
    assert not auto.step()
    service.connected = True
    auto.invalidate("gemini")
    for _ in range(36):
        assert auto.step()
    assert not auto.step()
    assert service.calls.count("/v1beta/models") == 1
    assert len(service.prompts) == 36 and all(name == FLASH for name, _ in service.prompts)
    record = auto.select(ACTOR, "reasoning", "Hello")[0]
    assert record.name == FLASH
    assert not auto.select(ACTOR, "coding", "Hello")
    api = OpenAICompatibility(auto.directory.catalog, POLICY, service, select=auto.select)
    assert api._route(ACTOR, "potbot", "Answer this")[0]["model"] == FLASH
    assert api._route(ACTOR, "gemini/" + FLASH)[0]["model"] == FLASH
    status = json.dumps(auto.catalog(ACTOR))
    assert service.key not in status and record.revision not in status
    service.key = "rotated-test-key"
    assert not auto.select(ACTOR, "reasoning", "Hello")
    auto.invalidate("gemini")
    assert not auto.step() and auto.held["gemini"] == "free_project_confirmation_required"
    fresh = start({**SMALL, "confirmed_free": {"gemini": "new-confirmed-project"}})
    assert fresh.step() and not fresh.select(ACTOR, "reasoning", "Hello")
    service.connected = False
    fresh.invalidate("gemini")
    assert not fresh.step() and not fresh.scores


@pytest.mark.parametrize(
    ("policy", "options", "hold"),
    [
        (HostedPolicy(), SMALL, "policy_required"),
        (replace(POLICY, allow_prompt_disclosure=False), SMALL, "policy_required"),
        (replace(POLICY, rules=(replace(HOSTED, output_microunits_per_million=1),)), SMALL, "paid"),
        (POLICY, {}, "free_project_confirmation_required"),
    ],
)
def test_no_unauthorized_provider_request(rig, policy, options, hold):
    service, start = rig
    service.connected = True
    auto = start(options, policy)
    assert not auto.step() and auto.held["gemini"] == hold
    assert service.calls == ["/api/tags"]


def test_bad_completion_and_cutoff_cannot_qualify(rig):
    service, start = rig
    service.connected = True
    service.identity = "wrong-model"
    auto = start()
    assert auto.step()
    assert auto.scores[0].errors == 1 and auto.scores[0].total == 0
    service.identity = FLASH
    service.finish = "MAX_TOKENS"
    assert auto.step()
    assert auto.scores[1].passed == 0 and auto.scores[1].total == 1
    assert not auto.select(ACTOR, "reasoning", "Hello")


def test_gemini_model_drift_multiple_answers_and_blocked_finish():
    decoder = StreamDecoder("gemini")
    list(decoder.feed("", json.dumps({"modelVersion": FLASH})))
    with pytest.raises(ProviderAPIError):
        list(decoder.feed("", json.dumps({"modelVersion": "other"})))
    with pytest.raises(ProviderAPIError):
        list(StreamDecoder("gemini").feed("", json.dumps({"candidates": [{}, {}]})))
    decoder = StreamDecoder("gemini")
    list(
        decoder.feed(
            "",
            json.dumps(
                {
                    "promptFeedback": {"blockReason": "SAFETY"},
                    "candidates": [{"content": {"parts": [{"text": "3"}]}, "finishReason": "STOP"}],
                }
            ),
        )
    )
    assert decoder.reason == "refusal"


def test_crash_reservation_daily_limit_retry_and_old_receipt():
    now = [86400.0]
    evidence = Evidence(Fixture(), ACTOR, "scope", Settings(local_daily=2), lambda: now[0])

    def claim():
        return evidence.inspect([TINY], reserve=True)[1]

    first = claim()
    assert first and claim() is None
    now[0] += 1201
    second = claim()
    assert second
    evidence.finish(first, Grade(True, 5, 7))
    evidence.finish(second, None)
    assert claim() is None
    scores, _ = evidence.inspect([TINY])
    assert scores[0].errors == 1 and scores[0].total == 0
    now[0] += 86400
    third = claim()
    evidence.finish(third, Grade(True, 5, 7))
    evidence.finish(third, Grade(True, 5, 7))
    scores, _ = evidence.inspect([TINY])
    assert scores[0].passed == scores[0].total == 1


def test_invalid_policy_or_settings_cannot_keep_scored_route(rig):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start()
    assert auto.step()
    auto.settings_path.write_text('{"enabled":false}')
    assert not auto.step() and auto.state == "configuration_changed_restart_required"
    assert not auto.select(ACTOR, "reasoning", "Hello")
    for bad in [
        {"enabled": 1},
        {"hosted_daily": -1},
        {"targets": {"simple": True}},
        {"confirmed_free": {"gemini": True}},
        {"typo": 0},
    ]:
        with pytest.raises(InvalidInputError):
            start(bad)
    assert not start({"enabled": False}).step()


def test_auto_reasoning_invokes_pinned_local_without_disclosing_to_hosted(rig):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start()
    api = OpenAICompatibility(
        auto.directory.catalog, POLICY, service, select=auto.select, max_potbot_calls=1
    )
    with pytest.raises(CompatibilityError):
        api._route(ACTOR, "potbot", "Hello")
    assert auto.step()
    auto.scores = [Score(TINY, "reasoning", "simple", 60, 12, 12, 144, 500)]
    request = parse_chat({"model": "potbot", "messages": [{"role": "user", "content": "Hello"}]})
    result = api.stream(ACTOR, request, lambda text: None, "manual")
    assert result.text == "local reply" and result.provider == "ollama"
    assert service.prompts[-1] == (TINY.name, "USER: Hello")
    with pytest.raises(CompatibilityError):
        api._route(ACTOR, "potbot", "Compare this and verify")


def test_auto_coding_binds_smallest_local_and_explicit_selection_bypasses_ranking(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(BIG), tag(TINY)]
    auto = start()
    assert auto.step()
    auto.scores = [Score(m, "coding", "simple", 60, 12, 12, 144, 500) for m in (BIG, TINY)]
    coding = HomeCoding(
        service, replace(POLICY, rules=tuple(reversed(POLICY.rules))), select=auto.select
    )
    monkeypatch.setattr(coding, "_row", lambda *a, **k: {})
    repo = str(uuid4())
    seen = []
    monkeypatch.setattr(
        coding,
        "preflight",
        lambda *a: dict(repository=repo, revision="a" * 40, digest="b" * 64, editable=["main.py"]),
    )
    monkeypatch.setattr(coding, "_enqueue", lambda *args: seen.append(args[4]))
    monkeypatch.setattr(coding, "inspect", lambda *args: {})
    monkeypatch.setattr(
        "potbot.controller.home_coding.TaskService",
        lambda db: SimpleNamespace(
            submit=lambda *a: dict(task_id=str(uuid4()), current_contract={"id": str(uuid4())}),
            transition=lambda *a, **kw: None,
        ),
    )
    from potbot.tools.coding_linux import CHECKS

    body = dict(
        repository=repo,
        revision="a" * 40,
        digest="b" * 64,
        tracked=True,
        checks=[next(iter(CHECKS))],
        run=str(uuid4()),
        model="auto",
        goal="Fix typo",
        acceptance="Correct output",
    )
    coding.start(ACTOR, body)
    assert seen[-1]["model"] == TINY.name and seen[-1]["pin"] == PIN
    auto.scores = []
    with pytest.raises(ScopeDeniedError):
        coding.start(ACTOR, body)
    coding.start(ACTOR, {**body, "model": BIG.name})
    assert seen[-1]["model"] == BIG.name and seen[-1]["routing"] == "operator override"


def test_service_lifespan_starts_only_on_enter_and_stops_on_exit(rig, monkeypatch):
    _, start = rig
    auto = start()
    entered = Event()

    def step():
        entered.set()
        return False

    monkeypatch.setattr(auto, "step", step)
    app = FastAPI()
    auto.install(app)
    assert not entered.is_set()
    with TestClient(app):
        assert entered.wait(5)
    assert auto.stop.is_set() and auto.state == "stopped"


def test_structured_answers_reject_duplicate_keys_types_extra_and_instructions():
    q = probe("reasoning", "simple", 3)
    value = q.expected
    for bad in [
        '{"answer":true}',
        f'{{"answer":0,"answer":{value}}}',
        f'{{"answer":{value},"extra":0}}',
    ]:
        assert not q.accepts(bad)
    patch = probe("coding", "standard", 3)
    assert not patch.accepts(str(patch.expected))
    assert not patch.accepts(correct(patch).replace("main.py", "../../main.py"))
    assert patch.accepts(correct(patch))


def test_hosted_coding_alias_does_not_grant_reasoning_and_rechecks_dispatch(rig):
    service, start = rig
    service.connected = True
    policy = HostedPolicy(True, (replace(HOSTED, roles=("coding",)),))
    auto = start(policy=policy)
    assert auto.step()
    auto.scores = [replace(auto.scores[0], total=12, passed=12)]
    backend = OpenAICompatibility(auto.directory.catalog, policy, service, select=auto.select)
    assert backend.model(ACTOR, "potbot-coding")["id"] == "potbot-coding"
    route = backend._route(ACTOR, "potbot-coding", "Fix this")[0]
    assert route["model"] == FLASH
    assert auto.catalog(ACTOR)["automatic_routing"]["decision_tree"]["coding"]["simple"] == [
        {"provider": "gemini", "model": FLASH}
    ]
    with pytest.raises(CompatibilityError):
        backend._route(ACTOR, "potbot", "Fix this")
    service.key = "different-fixture"
    options = {"max_output_tokens": 16, "temperature": 0, "top_p": None}
    with pytest.raises(CompatibilityError, match="connection changed"):
        backend._invoke(route, "", "private prompt", options, lambda text: None, "turn")
    assert len(service.prompts) == 1


def test_unrelated_provider_grant_does_not_restart_local_benchmark(rig):
    service, start = rig
    service.tags = [tag(TINY)]
    first = start(policy=HostedPolicy(False, (LOCAL,)))
    assert first.step()
    restarted = start()
    restarted.step()
    assert len(service.prompts) == len(set(service.prompts)) == 2
    assert sum(s.total for s in restarted.scores) == 2


@pytest.mark.parametrize(
    "options",
    [
        {"minimum_available_ram_mib": -1},
        {"minimum_available_ram_mib": True},
        {"minimum_available_ram_mib": 1.5},
        {"measure_runner_memory": 1},
        {"maximum_runner_mib": 64},
        {"measure_runner_memory": True, "maximum_runner_mib": 0},
        {"measure_runner_memory": True, "maximum_runner_mib": True},
    ],
)
def test_strict_memory_options(rig, options):
    with pytest.raises(InvalidInputError):
        rig[1](options)


def test_unknown_and_low_ram_hold_before_claim_and_recover(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start({**SMALL, "local_daily": 1})
    for amount, reason in [(None, "ram_unknown"), (512 * MIB - 1, "ram_reserve")]:
        monkeypatch.setattr(resources, "available_ram_bytes", lambda amount=amount: amount)
        assert not auto.step() and not service.prompts
        assert {s.view()["benchmark_hold"] for s in auto.scores} == {reason}
        with auto.evidence.transaction() as db:
            assert not db.get("quota")
            assert not db.get("active")
    # The exact digest is already resident, so only the reserve is needed.
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 512 * MIB)
    assert auto.step() and not auto.step()
    assert len(service.prompts) == 1
    assert auto.scores[0].loaded_max_bytes == TINY.size
    assert auto.scores[0].runner_peak_bytes is None


def test_cold_estimate_and_untrusted_residency_cannot_bypass_reserve(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start()
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 512 * MIB + TINY.size - 1)
    for rows in (
        [],
        [tag(BIG)],
        [tag(replace(TINY, revision=BIG.revision))],
        [tag(TINY), tag(TINY)],
        [{**tag(TINY), "size_vram": False}],
    ):
        monkeypatch.setattr(
            "potbot.evaluation.routing_discovery.local_inventory",
            lambda *, resident=False, rows=rows: rows if resident else service.tags,
        )
        assert not auto.step()
        assert all(s.benchmark_hold == "ram_reserve" for s in auto.scores)
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 512 * MIB + TINY.size)
    assert auto.step()
    assert len(service.prompts) == 1


@pytest.mark.parametrize("reason", ["ram_reserve", "ram_unknown", "busy"])
def test_dispatch_race_releases_unused_ticket_without_recording_error(rig, monkeypatch, reason):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start({**SMALL, "local_daily": 1})
    reads = iter([4096 * MIB, None if reason == "ram_unknown" else 30 * MIB])
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: next(reads))
    if reason == "busy":
        idle = iter([True, False])
        monkeypatch.setattr(auto, "_idle", lambda: next(idle))
    assert not auto.step() and auto.state == reason
    assert "/api/chat" not in service.calls
    with auto.evidence.transaction() as db:
        assert db["quota"]["local"]["count"] == 0
        assert not db.get("active")
        assert all(
            not row.get("total") and not row.get("errors") for row in db["evidence"].values()
        )
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 4096 * MIB)
    monkeypatch.setattr(auto, "_idle", lambda: True)
    assert auto.step() and not auto.step()
    assert len(service.prompts) == 1


def test_hosted_pool_remains_independent_of_local_memory_and_settings(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    service.connected = True
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: None)
    monkeypatch.setattr(
        resources, "snapshot_ollama_process", lambda *_: pytest.fail("unexpected sampling")
    )
    auto = start()
    assert auto.step()
    strict = start({**SMALL, "measure_runner_memory": True, "maximum_runner_mib": 1})
    assert strict.step()
    assert [name for name, _ in service.prompts] == [FLASH, FLASH]
    assert sum(s.total for s in strict.scores if not s.model.local) == 2
    assert all(s.runner_peak_bytes is None and s.loaded_max_bytes is None for s in strict.scores)


def test_measurements_require_matching_cpu_residency():
    from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment

    observer = resources.RunnerObservation(PIN, False)
    assert observer.readings() == (None, None)
    for digest, vram in [(BIG.revision, 0), (PIN, 100)]:
        sample = capture_ollama_deployment("sha256:" + digest, {}, {"size": 5, "size_vram": vram})
        with pytest.raises(InvalidInputError):
            observer.observe(sample.to_dict(), False)
    sample = capture_ollama_deployment("sha256:" + PIN, {}, {"size": 5, "size_vram": 0})
    observer.observe(sample.to_dict(), True)
    with pytest.raises(InvalidInputError):
        observer.observe(sample.to_dict(), False)
    assert observer.readings() == (5, None)
    for bad in [0, -1, True, "12", 5.6, 2**63]:
        with pytest.raises(InvalidInputError):
            Grade(True, 1, 2, runner_peak_bytes=bad)


def test_verified_peak_and_cap_survive_restart_and_apply_across_roles(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    options = {**SMALL, "measure_runner_memory": True, "maximum_runner_mib": 850}
    sentinel = "private-fixture-process-id"
    monkeypatch.setattr(resources, "snapshot_ollama_process", lambda origin: sentinel)
    samples = iter([850 * MIB, 851 * MIB])

    def finish(origin, revision, before):
        assert revision == PIN and before == sentinel and origin.endswith(":11438")
        return SimpleNamespace(peak_rss_bytes=next(samples))

    monkeypatch.setattr(resources, "finish_ollama_process_memory", finish)
    auto = start(options)
    assert auto.step()
    assert auto.scores[0].runner_samples == auto.scores[0].loaded_samples == 1
    assert auto.scores[0].runner_peak_bytes == 850 * MIB
    assert auto.step()
    assert not auto.step()
    restarted = start(options)
    assert not restarted.step()
    assert all(
        s.status == "runner_limit_exceeded" and s.deployment_peak_bytes == 851 * MIB
        for s in restarted.scores
    )
    assert all(not restarted.select(ACTOR, role, "Hello") for role in ROLES)
    assert sentinel.encode() not in service.ledger.encode()
    assert sentinel not in json.dumps(auto.catalog(ACTOR))
    higher = start({**options, "maximum_runner_mib": 851, "local_daily": 0})
    assert not higher.step()
    assert sum(s.total for s in higher.scores) == 2
    assert all(s.status == "pending" for s in higher.scores)
    assert len(service.prompts) == 2


def test_strict_missing_evidence_never_grants_route_or_reuses_advisory_grades(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    options = {**SMALL, "measure_runner_memory": True}
    monkeypatch.setattr(resources, "snapshot_ollama_process", lambda *_: None)
    advisory = start(options)
    assert advisory.step() and advisory.scores[0].total == 1
    assert advisory.scores[0].runner_samples == 0
    strict = start({**options, "maximum_runner_mib": 500})
    assert not strict.step() and strict.state == "runner_unverified"
    assert sum(s.total for s in strict.scores) == 0 and len(service.prompts) == 1
    monkeypatch.setattr(resources, "snapshot_ollama_process", lambda *_: object())
    monkeypatch.setattr(resources, "finish_ollama_process_memory", lambda *_: None)
    assert strict.step()
    assert sum(s.errors for s in strict.scores) == 1 and not any(s.total for s in strict.scores)
    incomplete = replace(strict.scores[0], total=12, passed=12)
    assert incomplete.status == "runner_unverified"
    strict.scores = [incomplete]
    assert not strict.select(ACTOR, incomplete.role, "Hello")


def test_operator_choices_explain_snapshot_and_preserve_scope(rig, monkeypatch):
    service, start = rig
    auto = start()

    def report():
        return auto.catalog(ACTOR)["automatic_routing"]

    assert report()["decisions"]["coding"]["standard"]["state"] == "awaiting_scan"
    assert not auto.step()
    assert report()["decisions"]["coding"]["standard"]["state"] == "no_evidence"
    small = Score(TINY, "coding", "simple", 60, 12, 12)
    peer = replace(small, model=BIG)
    large = replace(BIG, parameters=10_000_000_000, name="larger")
    ungranted = replace(small, model=replace(TINY, name="blocked", granted=False))
    pending = replace(small, level="standard", total=1, passed=1)
    failed = replace(peer, level="complex", passed=0)
    auto.scores = [replace(peer, model=large), peer, ungranted, small, pending, failed]
    calls = service.calls.copy()
    monkeypatch.setattr(
        auto.discovery, "current", lambda _: pytest.fail("catalog probed credentials")
    )
    summary = report()
    choices = summary["decisions"]["coding"]
    assert summary["decision_basis"] == "last_scan"
    assert choices["simple"] == {
        "state": "available",
        "required": 12,
        "target_percent": 60,
        "preferred": {
            "provider": "ollama",
            "model": TINY.name,
            "passed": 12,
            "completed": 12,
            "reason": "parameters",
        },
        "fallbacks": [
            {
                "provider": "ollama",
                "model": BIG.name,
                "passed": 12,
                "completed": 12,
                "reason": "parameters",
            },
            {
                "provider": "ollama",
                "model": "larger",
                "passed": 12,
                "completed": 12,
                "reason": "last_eligible",
            },
        ],
        "excluded": {"grant_required": 1},
    }
    assert choices["standard"]["state"] == "insufficient_evidence"
    assert choices["standard"]["excluded"] == {"pending": 1}
    assert choices["complex"]["state"] == "no_eligible_model"
    assert choices["complex"]["excluded"] == {"below_target": 1}
    assert summary["decisions"]["reasoning"]["simple"]["preferred"] is None
    assert PIN not in json.dumps(summary)
    assert service.calls == calls and not service.prompts
    auto.scanned -= 121
    stale = report()
    expired = stale["decisions"]["coding"]["simple"]
    assert expired["state"] == "stale" and expired["preferred"] is None
    assert not expired["fallbacks"] and not stale["decision_tree"]["coding"]["simple"]
    auto.invalidate("gemini")
    assert report()["decisions"]["coding"]["simple"]["state"] == "awaiting_scan"
    disabled = start({"enabled": False})
    assert (
        disabled.catalog(ACTOR)["automatic_routing"]["decisions"]["coding"]["simple"]["state"]
        == "disabled"
    )


def test_operator_choices_explain_targets_and_incomplete_memory(rig):
    _, start = rig
    auto = start({"targets": {"simple": 60, "standard": 95, "complex": 100}})
    assert not auto.step()
    a = Score(
        TINY,
        "reasoning",
        "simple",
        60,
        12,
        12,
        runner_samples=12,
        runner_peak_bytes=200,
        loaded_samples=12,
        loaded_max_bytes=90,
    )
    b = replace(
        a,
        model=replace(BIG, parameters=TINY.parameters),
        runner_peak_bytes=100,
        loaded_max_bytes=100,
    )

    def decide(*scores):
        auto.scores = list(scores)
        return auto.catalog(ACTOR)["automatic_routing"]["decisions"]["reasoning"]

    choice = decide(a, b)
    assert choice["simple"]["preferred"]["reason"] == "runner_peak_bytes"
    assert choice["simple"]["preferred"]["model"] == BIG.name
    assert choice["standard"]["required"] == sample_size(95)
    assert choice["complex"]["state"] == "unattainable_target"
    other = replace(a, model=replace(TINY, name="third"), runner_samples=11, loaded_max_bytes=300)
    branch = decide(a, b, other)["simple"]
    assert branch["preferred"]["model"] == TINY.name
    assert branch["preferred"]["reason"] == "loaded_max_bytes"
    assert decide(a)["simple"]["preferred"]["reason"] == "only_eligible"


def test_only_comparable_peaks_break_parameter_ties_in_tree_and_dispatch(rig):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start()
    assert auto.step()
    peer = replace(BIG, parameters=TINY.parameters)
    small = Score(
        TINY,
        "coding",
        "simple",
        60,
        12,
        12,
        loaded_samples=12,
        loaded_max_bytes=800 * MIB,
        runner_samples=12,
        runner_peak_bytes=1000 * MIB,
    )
    other = replace(small, model=peer, loaded_max_bytes=900 * MIB, runner_peak_bytes=700 * MIB)
    unrelated = replace(other, role="reasoning", runner_samples=0, loaded_samples=0)

    def routes(a, b):
        auto.scores = [a, b, unrelated]
        selected = auto.select(ACTOR, "coding", "Hello")
        branch = auto.catalog(ACTOR)["automatic_routing"]["decision_tree"]["coding"]["simple"]
        assert [m.name for m in selected] == [r["model"] for r in branch]
        return selected

    assert routes(small, other) == [peer, TINY]
    assert routes(small, replace(other, runner_samples=11)) == [TINY, peer]
    assert routes(
        small, replace(other, runner_samples=0, runner_peak_bytes=None, loaded_max_bytes=700 * MIB)
    ) == [peer, TINY]
    assert routes(
        small, replace(other, runner_samples=0, loaded_samples=11, loaded_max_bytes=700 * MIB)
    ) == [TINY, peer]
    assert routes(small, replace(other, model=BIG)) == [TINY, BIG]


def test_aggregate_expiry_missing_samples_and_duplicate_deferral():
    now = [86400.0]
    e = Evidence(Fixture(), ACTOR, "test", Settings(), lambda: now[0])
    _, claim = e.inspect([TINY], reserve=True)
    e.finish(claim, Grade(True, 4, 5))
    old, _ = e.inspect([TINY])
    assert old[0].total == 1 and old[0].runner_peak_bytes is None
    for i in range(12):
        _, claim = e.inspect([TINY], reserve=True)
        assert claim
        grade = Grade(True, 4, 5, (20 - i) * MIB, (22 - i) * MIB)
        e.finish(claim, grade)
        e.finish(claim, grade)
        e.defer(claim)
    rows, _ = e.inspect([TINY])
    assert rows[1].runner_samples == 2 and rows[1].runner_peak_bytes == 22 * MIB
    assert rows[1].loaded_samples == 2 and rows[1].loaded_max_bytes == 20 * MIB
    _, claim = e.inspect([TINY], reserve=True)
    e.defer(claim)
    e.defer(claim)
    with e.transaction() as db:
        assert db["quota"]["local"]["count"] == 13
    now[0] += 91 * 86400
    assert not any(s.total for s in e.inspect([TINY])[0])
    with e.transaction() as db:
        assert not db["evidence"]


def test_evicted_after_claim_rechecks_size_before_cold_load(rig, monkeypatch):
    service, start = rig
    service.tags = [tag(TINY)]
    auto = start()
    # Capacity sees a resident model. By dispatch it has been unloaded.
    monkeypatch.setattr(resources, "available_ram_bytes", lambda: 512 * MIB + 1)
    original = service.handle
    count = 0

    def handle(request):
        nonlocal count
        if request.url.path == "/api/ps":
            count += 1
            if count > 1:
                return httpx.Response(200, json={"models": []})
        return original(request)

    service.handle = handle
    assert not auto.step() and auto.state == "ram_reserve"
    assert count == 2 and "/api/chat" not in service.calls
    with auto.evidence.transaction() as db:
        assert db["quota"]["local"]["count"] == 0


def test_earlier_peak_protects_later_cold_load_across_branches():
    evidence = Evidence(Fixture(), ACTOR, "private", Settings(measure_runner_memory=True))
    _, attempt = evidence.inspect([TINY], reserve=True)
    evidence.finish(attempt, Grade(True, 4, 3, 600 * MIB, 860 * MIB))
    scores, held = evidence.inspect([TINY], reserve=True, capacity=resources.Capacity(800 * MIB))
    assert held is None and all(s.benchmark_hold == "ram_reserve" for s in scores)
    assert all(s.cold_bytes == 860 * MIB for s in scores)
    _, allowed = evidence.inspect([TINY], reserve=True, capacity=resources.Capacity(860 * MIB))
    assert allowed
    assert allowed.score.total == 0
    evidence.defer(allowed)


def test_linux_available_reads_memavailable_and_preserves_unknown(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(resources.sys, "platform", "linux")
        patch.setattr(
            resources.Path,
            "read_text",
            lambda *a, **kw: "MemFree: 512 kB\nMemAvailable:    7000 kB\n",
        )
        assert resources.available_ram_bytes() == 7000 * 1024
        patch.setattr(resources.Path, "read_text", lambda *a, **kw: "MemTotal: 5000 kB\n")
        assert resources.available_ram_bytes() is None


def test_simple_preference_needs_live_exact_qualification_and_preserves_harder_order(rig, tmp_path):
    _, start = rig
    (tmp_path / "simple-local-preference.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "branches": {
                    role: {"model": BIG.name, "manifest_sha256": BIG.revision} for role in ROLES
                },
            }
        )
    )
    auto = start()
    n = sample_size(60)
    exact = Score(BIG, "reasoning", "simple", 60, n, n)
    small = Score(TINY, "reasoning", "simple", 60, n, n)
    auto.scanned = time.monotonic()
    for candidate in (
        replace(exact, total=n - 1, passed=n - 1),
        replace(exact, model=replace(BIG, granted=False)),
        replace(exact, model=replace(BIG, revision="c" * 64)),
        replace(exact, model=replace(BIG, provider="gemini")),
    ):
        auto.scores = [small, candidate]
        branch = auto.catalog(ACTOR)["automatic_routing"]["decisions"]["reasoning"]["simple"]
        assert branch["preferred"]["model"] == TINY.name
        assert branch["configured_preference"]["state"] == "awaiting_qualified_deployment"
        assert auto.select(ACTOR, "reasoning", "Add two numbers")[0] == TINY
    auto.scores = [
        small,
        exact,
        replace(small, level="standard"),
        replace(exact, level="standard"),
        replace(small, role="coding"),
        replace(exact, role="coding"),
    ]
    branches = auto.catalog(ACTOR)["automatic_routing"]["decisions"]
    assert branches["reasoning"]["simple"]["preferred"]["reason"] == "operator_preferred"
    assert branches["coding"]["simple"]["preferred"]["model"] == BIG.name
    assert branches["reasoning"]["standard"]["preferred"]["model"] == TINY.name
    assert auto.select(ACTOR, "reasoning", "Add two numbers") == [BIG, TINY]
    assert auto.select(ACTOR, "coding", "Add two numbers") == [BIG, TINY]
    assert auto.select(ACTOR, "reasoning", "Compare numbers") == [TINY, BIG]
    assert auto.select(ACTOR, "reasoning", None) == [TINY, BIG]
    (tmp_path / "simple-local-preference.json").unlink()
    assert auto.select(ACTOR, "reasoning", "Add two numbers") == []


@pytest.mark.parametrize(
    "bad",
    [
        {
            "schema_version": 1,
            "branches": {"standard": {"model": "tiny:latest", "manifest_sha256": PIN}},
        },
        {
            "schema_version": 1,
            "branches": {"reasoning": {"model": "tiny:latest", "manifest_sha256": "unverified"}},
        },
    ],
)
def test_rejects_unscoped_or_unpinned_preferences(rig, tmp_path, bad):
    _, start = rig
    (tmp_path / "simple-local-preference.json").write_text(json.dumps(bad))
    with pytest.raises(InvalidInputError, match="simple-local-preference"):
        start()


@pytest.mark.parametrize("port", [11434, 11439, 28119])
def test_operator_bound_gpu_runner_is_loopback_and_requires_residency(port):
    from potbot.models.ollama_runner import LocalOllamaRunner
    from potbot.models.providers import HostedProviderClient, ProviderCompleted

    runner = LocalOllamaRunner(port, "gpu")
    rule = replace(LOCAL, model=BIG.name, ollama_manifest_sha256=BIG.revision, ollama_runner=runner)
    policy = HostedPolicy.from_dict(HostedPolicy(False, (LOCAL, rule)).to_dict())
    assert policy.local_runner(TINY.name).port == 11438
    assert policy.local_runner(BIG.name) == runner
    request, _, _ = policy.request(
        {"provider": "ollama", "model": BIG.name, "role": "reasoning"},
        {"prompt": "Add two and two.", "max_output_tokens": 8},
    )
    mode = "ready"
    sends = []

    def handler(wire):
        assert str(wire.url).startswith(f"http://127.0.0.1:{port}/api/")
        assert "Authorization" not in wire.headers
        sends.append((wire.method, wire.url.path))
        entry = tag(BIG)
        if wire.url.path == "/api/tags":
            if mode == "remote":
                entry["remote_host"] = "https://untrusted.invalid"
            return httpx.Response(200, json={"models": [entry]})
        if wire.url.path == "/api/ps":
            entry["size_vram"] = (
                0
                if mode in ("cpu", "drops") and (mode == "cpu" or ("POST", "/api/chat") in sends)
                else 1024
            )
            return httpx.Response(200, json={"models": [] if mode == "cold" else [entry]})
        assert wire.method == "POST" and wire.url.path == "/api/chat"
        body = json.loads(wire.content)
        assert "num_gpu" not in body["options"]
        assert body["messages"] == [{"role": "user", "content": "Add two and two."}]
        return httpx.Response(
            200,
            json={
                "model": BIG.name,
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": "4"},
                "prompt_eval_count": 6,
                "eval_count": 1,
            },
        )

    def no_secrets(_):
        pytest.fail("A loopback runner must not resolve any secret")

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        client = HostedProviderClient(
            no_secrets,
            http_client=transport,
            authorize=policy.authorize,
            **policy.transport_options(),
        )
        assert isinstance(list(client.stream(request, uuid4()))[-1], ProviderCompleted)
        for mode, expected in (
            ("cpu", "unverified_gpu_residency"),
            ("cold", "gpu_model_not_preloaded"),
            ("remote", "unverified_local_model_identity"),
            ("drops", "unverified_gpu_residency"),
        ):
            sends.clear()
            with pytest.raises(ProviderAPIError) as exc:
                list(client.stream(request, uuid4()))
            assert exc.value.provider_error_code == expected
            assert (("POST", "/api/chat") in sends) == (mode == "drops")


def test_automatic_router_discovers_bound_runners_without_reusing_cpu_scores(rig, monkeypatch):
    from potbot.evaluation import routing_discovery as discovery
    from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner

    _, start = rig
    local = LocalOllamaRunner(11434, "gpu")
    shared = LocalOllamaRunner(11439, "gpu")
    another = replace(BIG, name="shared:latest", revision="c" * 64)
    policy = HostedPolicy(
        False,
        (
            LOCAL,
            replace(
                LOCAL, model=BIG.name, ollama_manifest_sha256=BIG.revision, ollama_runner=local
            ),
            replace(
                LOCAL,
                model=another.name,
                ollama_manifest_sha256=another.revision,
                ollama_runner=shared,
            ),
        ),
    )
    resident = True

    def inventory(*, resident=False, runner=DEFAULT_OLLAMA_RUNNER):
        rows = {
            DEFAULT_OLLAMA_RUNNER: [tag(TINY), tag(BIG)],
            local: [tag(BIG)],
            shared: [tag(another)],
        }[runner]
        if resident:
            for row in rows:
                row["size_vram"] = 1024 if runner.device == "gpu" else 0
            if runner == shared and not readiness[0]:
                return []
        return rows

    readiness = [resident]
    monkeypatch.setattr(discovery, "local_inventory", inventory)
    auto = start(policy=policy)
    candidates, _ = auto.discovery.scan()
    assert [x.name for x in candidates] == [TINY.name, BIG.name, another.name]
    assert not candidates[0].profile and len({x.profile for x in candidates}) == 3
    assert all(auto.discovery.current(x) for x in candidates)
    assert not auto.discovery.current(replace(candidates[1], profile=""))
    readiness[0] = False
    new, held = auto.discovery.scan()
    assert [x.name for x in new] == [TINY.name, BIG.name]
    assert held["ollama:11439"] == "gpu_model_not_preloaded"
    assert discovery.benchmark_capacity(512, policy).resident == frozenset(
        ((TINY.name, TINY.revision), (BIG.name, BIG.revision))
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"port": 11438, "device": "gpu"},
        {"port": True, "device": "cpu"},
        {"port": 11434, "device": "gpu", "host": "example.invalid"},
    ],
)
def test_runner_config_cannot_change_host_or_cpu_binding(raw):
    data = HostedPolicy(False, (LOCAL,)).to_dict()
    data["rules"][0]["ollama_runner"] = raw
    with pytest.raises(InvalidInputError):
        HostedPolicy.from_dict(data)


def test_explicit_difficulty_overrides_prompt_estimate(rig, monkeypatch):
    service, start = rig
    router = start()
    router.scanned = time.monotonic()
    router.scores = [
        Score(TINY, "reasoning", "simple", 60, total=sample_size(60), passed=sample_size(60)),
        Score(BIG, "reasoning", "complex", 60, total=sample_size(60), passed=sample_size(60)),
    ]
    monkeypatch.setattr(router, "_current", lambda: True)
    monkeypatch.setattr(router.discovery, "current", lambda model, **kw: True)
    assert router.select(ACTOR, "reasoning", "short") == [TINY]
    assert router.select(ACTOR, "reasoning", "short", "difficult") == [BIG]


def test_live_gpu_qualification_uses_pinned_generation_and_counts_receipt(rig, monkeypatch):
    from potbot.models.ollama_generation_profile import LocalGenerationProfile
    from potbot.models.ollama_runner import LocalOllamaRunner

    service, start = rig
    runner = LocalOllamaRunner(11455, "gpu")
    profile = LocalGenerationProfile(4096, 2, 99, True, 839, 2048, 180)
    rule = replace(
        LOCAL,
        model=BIG.name,
        ollama_manifest_sha256=BIG.revision,
        ollama_runner=runner,
        ollama_generation=profile,
    )
    policy = HostedPolicy(False, (rule,))
    assert HostedPolicy.from_dict(policy.to_dict()) == policy
    captured = []
    observations = []

    def handle(request):
        if request.url.port == 11438:
            return httpx.Response(200, json={"models": []})
        assert request.url.port == 11455
        if request.url.path in ("/api/tags", "/api/ps"):
            entry = tag(BIG)
            entry["size_vram"] = entry["size"] // 2
            return httpx.Response(200, json={"models": [entry]})
        body = json.loads(request.content)
        captured.append(body)
        assert body["think"] is True
        assert body["options"] == {
            "num_ctx": 4096,
            "num_thread": 2,
            "num_gpu": 99,
            "seed": 839,
            "temperature": 0.0,
            "num_predict": 2048,
        }
        answer = service.answers[body["messages"][-1]["content"]]
        return httpx.Response(
            200,
            json={
                "model": BIG.name,
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 8,
                "eval_count": 120,
                "message": {
                    "role": "assistant",
                    "content": answer,
                    "thinking": "not public output",
                },
            },
        )

    monkeypatch.setattr(service, "handle", handle)
    monkeypatch.setattr(
        resources, "snapshot_ollama_process", lambda origin: observations.append(origin) or "runner"
    )

    def finish(origin, revision, before):
        assert revision == BIG.revision and before == "runner"
        observations.append(origin)
        return SimpleNamespace(peak_rss_bytes=700 * MIB)

    monkeypatch.setattr(resources, "finish_ollama_process_memory", finish)
    auto = start({**SMALL, "measure_runner_memory": True}, policy)
    assert auto.step()
    scored = [s for s in auto.scores if s.total]
    assert len(scored) == 1 and scored[0].passed == 1 and scored[0].total == 1
    assert scored[0].loaded_samples == 1 and scored[0].runner_samples == 1
    assert observations == [runner.origin, runner.origin]
    assert len(captured) == 1
    assert "not public output" not in service.ledger
    changed = replace(rule, ollama_generation=replace(profile, seed=840))
    changed_policy = HostedPolicy(False, (changed,))
    old_candidate = local_candidates([tag(BIG)], policy, runner=runner)[0]
    new_candidate = local_candidates([tag(BIG)], changed_policy, runner=runner)[0]
    assert old_candidate.profile != new_candidate.profile
    next_auto = start({**SMALL, "local_daily": 0}, changed_policy)
    assert not next_auto.step()
    assert not any(s.total for s in next_auto.scores)


def test_gpu_observation_rejects_missing_or_wrong_residency():
    from potbot.evaluation.agentic_ollama_measurements import capture_ollama_deployment
    from potbot.models.ollama_runner import LocalOllamaRunner

    observer = resources.RunnerObservation(PIN, False, LocalOllamaRunner(11455, "gpu"))
    for digest, size, vram in [(PIN, 10, 0), (PIN, 10, None), (PIN, 10, 11), (BIG.revision, 10, 4)]:
        sample = capture_ollama_deployment(
            "sha256:" + digest, {}, {"size": size, "size_vram": vram}
        )
        assert sample is not None
        with pytest.raises(InvalidInputError):
            observer.observe(sample.to_dict(), True)
    sample = capture_ollama_deployment("sha256:" + PIN, {}, {"size": 10, "size_vram": 4})
    assert sample is not None
    observer.observe(sample.to_dict(), True)
    assert observer.readings() == (10, None)


def test_pinned_native_generation_rejects_mismatch_and_never_exposes_thinking():
    from potbot.models.ollama_generation_profile import LocalGenerationProfile
    from potbot.models.ollama_runner import LocalOllamaRunner
    from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body, parse_ollama_cpu_completion

    runner = LocalOllamaRunner(11455, "gpu")
    profile = LocalGenerationProfile(4096, 2, 99, True, 839, 2048, 180)
    rule = replace(LOCAL, ollama_runner=runner, ollama_generation=profile)
    policy = HostedPolicy(False, (rule,))
    request, _, _ = policy.request(
        {"provider": "ollama", "model": TINY.name, "role": "reasoning"},
        {"prompt": "Return 4", "max_output_tokens": 2048},
    )
    body = ollama_cpu_chat_body(request, runner, profile)
    assert body["think"] and body["options"]["seed"] == 839
    reply = {
        "model": TINY.name,
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 10,
        "eval_count": 150,
        "message": {"role": "assistant", "thinking": "private", "content": "4"},
    }
    assert parse_ollama_cpu_completion(request, reply, profile)[0] == "4"
    with pytest.raises(ProviderAPIError):
        parse_ollama_cpu_completion(request, reply)
    with pytest.raises(ProviderAPIError):
        ollama_cpu_chat_body(replace(request, seed=1), runner, profile)
    with pytest.raises(InvalidInputError):
        HostedPolicy(False, (rule,), max_output_tokens=128)
    with pytest.raises(InvalidInputError):
        replace(rule, ollama_runner=None)
