import hashlib
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from potbot.controller import public_home_test_routes
from potbot.controller.public_home_test_routes import ScopedPublicHomeRoutes
from potbot.controller.public_home_test_scope import PublicHomeTestScope
from potbot.controller.reasoning_investigation import (
    EvidenceFinding,
    EvidenceGateway,
    ReasoningInvestigator,
    RegisteredEvidenceTool,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.model_specialization import NODE_SPECIALIZATION
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_discovery import connection_id
from potbot.evaluation.routing_evidence import Score
from potbot.evaluation.routing_probes import sample_size
from potbot.models.hosted_policy import HostedPolicy, RateRule
from tests.unit.test_reasoning_investigation_r4 import _critique_for

TASK = "Read the approved public example target and report whether the displayed address matches."
MODEL = "gemini-3.6-flash"
ROLES = ("reasoning", "evaluation", "research", "synthesis")


def fixture():
    actor = WorkspaceContext(uuid4(), uuid4())
    grant = uuid4()
    policy = HostedPolicy(
        False, (RateRule("gemini", MODEL, 0, 0, ROLES, "gemini"),), 16384, 256, 90, 0
    )
    raw = {
        "schema": "potbot-public-home-test/v1",
        "purpose": "browser_public_observation",
        "confirm_public_synthetic": True,
        "io_profile": "raw-v1",
        "policy_sha256": policy.fingerprint,
        "max_invocations": 12,
        "max_output_tokens": 256,
        "routes": [
            {
                "provider": "gemini",
                "model": MODEL,
                "specialization": role,
                "difficulty": "complex",
                "profile_sha256": "b" * 64,
                "connection_sha256": "c" * 64,
                "protocol": "gemini",
                "response_format": "text" if role == "synthesis" else "json_object",
            }
            for role in ROLES
        ],
    }
    scope = PublicHomeTestScope.parse(
        raw,
        actor,
        grant,
        hashlib.sha256(TASK.encode()).hexdigest(),
        int(time.time() + 120),
    )
    return actor, grant, policy, raw, scope


def route(role):
    return {
        "provider": "gemini",
        "model": MODEL,
        "protocol": "gemini",
        "roles": [role],
        "_benchmark_connection": "c" * 64,
        "_qualified_hosted_route": {
            "specialization": role,
            "difficulty": "complex",
            "profile_sha256": "b" * 64,
        },
    }


def options(grant):
    return {"potbot_public_test_grant": str(grant), "max_output_tokens": 256}


def public_tool(source_ref="public-browser-observation"):
    def call(**kwargs):
        return (
            EvidenceFinding(
                source_ref,
                "a" * 64,
                "Approved public URL matched.",
                "sha256:" + "d" * 64,
            ),
        )

    return RegisteredEvidenceTool(
        "potbot.browser.observe.v1",
        "external_tools",
        "syn://type/potbot-contract-search-cog",
        call,
        query_hint="verify approved browser display URL",
        public_test_projection=True,
    )


def test_scope_requires_exact_route_and_current_policy():
    actor, grant, policy, raw, scope = fixture()
    scope.validate_run(actor, TASK, "", options(grant), policy)
    assert not policy.allow_prompt_disclosure
    confined = scope.confined_policy(policy)
    assert confined.allow_prompt_disclosure
    assert confined.max_cost_microunits == 0
    assert confined.max_output_tokens == 256
    assert confined.rules[0].model == MODEL
    assert not policy.allow_prompt_disclosure
    good = route("reasoning")
    assert scope.permits(good, "hypothesis_generator", policy)
    assert scope.permits(
        good,
        "hypothesis_generator",
        policy,
        options={
            "max_output_tokens": 256,
            "response_format": "json_object",
        },
    )
    for bad in (
        dict(good, model="other"),
        dict(good, _benchmark_connection="e" * 64),
        dict(
            good,
            _qualified_hosted_route={
                **good["_qualified_hosted_route"],
                "difficulty": "simple",
            },
        ),
        dict(good, roles=["reasoning", "research"]),
        dict(good, protocol="openai"),
    ):
        assert not scope.permits(bad, "hypothesis_generator", policy)
    assert not scope.permits(good, "critic", policy)
    assert not scope.permits(
        good, "hypothesis_generator", policy, options={"max_output_tokens": 256}
    )
    assert not scope.permits(good, "hypothesis_generator", HostedPolicy())
    for actor2, task, sys, opt in (
        (WorkspaceContext(uuid4(), uuid4()), TASK, "", options(grant)),
        (actor, TASK + " private", "", options(grant)),
        (actor, TASK, "private", options(grant)),
        (actor, TASK, "", {"max_output_tokens": 256}),
        (actor, TASK, "", dict(options(grant), temperature=0.5)),
    ):
        with pytest.raises(ScopeDeniedError):
            scope.validate_run(actor2, task, sys, opt, policy)
    for bad in (dict(raw, confirm_public_synthetic=False), dict(raw, purpose="other")):
        with pytest.raises(ScopeDeniedError):
            PublicHomeTestScope.parse(
                bad,
                actor,
                grant,
                hashlib.sha256(TASK.encode()).hexdigest(),
                int(time.time() + 120),
            )


def test_gateway_requires_exact_public_projection():
    _, _, _, _, scope = fixture()
    with pytest.raises(InvalidInputError):
        EvidenceGateway(
            (),
            public_test_scope=scope,
            public_test_current=lambda: True,
            public_test_claim=lambda: True,
        )
    with pytest.raises(InvalidInputError):
        EvidenceGateway(
            (
                RegisteredEvidenceTool(
                    "private",
                    "external_tools",
                    "syn://type/potbot-contract-search-cog",
                    lambda **k: (),
                ),
            ),
            public_test_scope=scope,
            public_test_current=lambda: True,
            public_test_claim=lambda: True,
        )
    gateway = EvidenceGateway(
        (public_tool(),),
        public_test_scope=scope,
        public_test_current=lambda: True,
        public_test_claim=lambda: True,
    )
    assert (
        gateway.search(
            channel="external_tools",
            query="verify approved browser display URL",
            run_id="run",
        )[0].source_ref
        == "public-browser-observation"
    )
    gateway = EvidenceGateway(
        (public_tool("private-artifact"),),
        public_test_scope=scope,
        public_test_current=lambda: True,
        public_test_claim=lambda: True,
    )
    with pytest.raises(ScopeDeniedError):
        gateway.search(
            channel="external_tools",
            query="verify approved browser display URL",
            run_id="run",
        )


def test_real_controller_public_task_role_admission(tmp_path):
    actor, grant, policy, _, scope = fixture()
    tool = public_tool()
    claimed = []

    def claim():
        if claimed:
            return False
        claimed.append(True)
        return True

    gateway = EvidenceGateway(
        (tool,),
        public_test_scope=scope,
        public_test_current=lambda: True,
        public_test_claim=claim,
    )
    engine = ReasoningInvestigator(root=tmp_path, gateway=gateway, policy=policy)
    calls = []

    def routing(role, payload):
        selected = route(NODE_SPECIALIZATION[role])
        return [dict(selected, model="not-approved"), selected]

    def invoke(candidate, system, prompt, opt, on_text, run_id, cancelled):
        role = candidate["roles"][0]
        assert candidate["model"] == MODEL
        assert "private-artifact" not in prompt
        calls.append(role)
        if "'hypotheses'" in system:
            value = json.dumps(
                {
                    "hypotheses": [
                        {
                            "hypothesis": "Check display URL",
                            "assumptions": [],
                            "questions": [
                                {
                                    "channel": "external_tools",
                                    "query": "verify approved browser display URL",
                                }
                            ],
                        }
                    ]
                }
            )
        elif "'evaluations'" in system:
            value = _critique_for(prompt)
        else:
            value = "Approved public URL matched."
        on_text(value)
        return (
            value,
            {"prompt_tokens": 25, "completion_tokens": 15, "total_tokens": 40},
            "stop",
        )

    kwargs = dict(
        context=actor,
        task=TASK,
        system="",
        models=[route("reasoning")],
        options=options(grant),
        invoke=invoke,
        on_text=lambda text: None,
        emit=lambda *a, **k: None,
        route_node=routing,
    )
    result = engine.run(run_id=uuid4().hex, **kwargs)
    assert result.text == "Approved public URL matched."
    assert result.evidence_status == "executed"
    assert calls == ["reasoning", "reasoning", "evaluation", "synthesis"]
    before = len(calls)
    with pytest.raises(ScopeDeniedError):
        engine.run(run_id=uuid4().hex, **dict(kwargs, options={"max_output_tokens": 256}))
    assert len(calls) == before
    with pytest.raises(ScopeDeniedError):
        engine.run(run_id=uuid4().hex, **kwargs)
    assert len(calls) == before


def test_chat_marker_only_single_user_home_turn():
    from potbot.api.openai_compat import CompatibilityError, parse_chat

    marker = str(uuid4())
    basic = {
        "model": "potbot",
        "messages": [{"role": "user", "content": TASK}],
        "potbot_public_test_grant": marker,
        "max_tokens": 256,
    }
    parsed = parse_chat(basic)
    assert parsed["potbot_public_test_grant"] == marker
    for bad in (
        dict(basic, potbot_public_test_grant="bad"),
        dict(basic, model="other"),
        dict(
            basic,
            messages=[{"role": "system", "content": "private"}, *basic["messages"]],
        ),
        dict(basic, messages=[*basic["messages"], *basic["messages"]]),
        dict(basic, temperature=0.2),
    ):
        with pytest.raises(CompatibilityError):
            parse_chat(bad)


def test_api_dispatch_unavailable_does_not_call_catalog_or_provider():
    from potbot.api.openai_compat import (
        CompatibilityError,
        OpenAICompatibility,
        parse_chat,
    )

    actor, grant, policy, _, _ = fixture()

    def never(*args, **kw):
        raise AssertionError(
            "Ordinary catalog/dispatch must not run for uninstalled scoped service"
        )

    compat = OpenAICompatibility(never, policy, object(), client_factory=never)
    body = parse_chat(
        {
            "model": "potbot",
            "messages": [{"role": "user", "content": TASK}],
            "potbot_public_test_grant": str(grant),
            "max_tokens": 256,
        }
    )
    with pytest.raises(CompatibilityError, match="Scoped public hosted Home"):
        compat.stream(actor, body, never, uuid4().hex)


def test_scoped_discovery_only_exact_live_qualified_models(monkeypatch, tmp_path):
    _, _, policy, _, scope = fixture()
    conn = connection_id("gemini", "synthetic-credential")
    profile = content_hash(["gemini", None])
    scope = replace(
        scope,
        routes=tuple(
            replace(r, connection_sha256=conn, profile_sha256=profile) for r in scope.routes
        ),
    )
    status = {"allowed": True, "qualified": False, "connected": True}
    calls = []

    class Credentials:
        def configured(self, provider):
            return provider == "gemini"

        def resolve(self, reference):
            assert reference == "secret://providers/gemini"
            return "synthetic-credential" if status["connected"] else "rotated"

    confined = scope.confined_policy(policy)

    class Directory:
        credentials = Credentials()
        policy = confined

        def discover(self, actor, provider):
            assert actor == scope.actor and provider == "gemini"
            calls.append("metadata")
            return {
                "models": [
                    {
                        "provider": provider,
                        "model": MODEL,
                        "protocol": "gemini",
                        "generation_enabled": True,
                        "text_generation": True,
                    },
                    {
                        "provider": provider,
                        "model": "unapproved",
                        "protocol": "gemini",
                        "generation_enabled": True,
                        "text_generation": True,
                    },
                ]
            }

    class Evidence:
        context = scope.actor
        settings = SimpleNamespace(enabled=True, specialized_routing=True)

        def confirmed(self, provider, connection):
            return provider == "gemini" and connection == conn

        def inspect(self, candidates, *, reserve, portable):
            assert reserve is False and len(candidates) == 1
            assert candidates[0].name == MODEL
            n = sample_size(90) if status["qualified"] else 0
            return [Score(candidates[0], "reasoning", "complex", 90, total=n, passed=n)], None

    monkeypatch.setattr(public_home_test_routes, "load_portable_quality", lambda *a: ({}, {}))
    monkeypatch.setattr(public_home_test_routes, "load_native_quality", lambda *a: ({}, {}))
    monkeypatch.setattr(public_home_test_routes, "difficulty", lambda q: "complex")
    selector = ScopedPublicHomeRoutes(
        scope,
        policy,
        Directory(),
        Evidence(),
        tmp_path / "providers.json",
        current=lambda: status["allowed"],
    )
    selector.refresh()
    assert calls == ["metadata"]
    assert not selector.select("hypothesis_generator", TASK)
    status["qualified"] = True
    picked = selector.select("hypothesis_generator", TASK)
    assert len(picked) == 1 and picked[0]["model"] == MODEL
    assert not selector.select("critic", TASK)
    status["connected"] = False
    assert not selector.select("hypothesis_generator", TASK)
    status["allowed"] = False
    with pytest.raises(ScopeDeniedError):
        selector.select("hypothesis_generator", TASK)


def test_home_api_scoped_dispatch_uses_real_graph_not_ordinary_route(monkeypatch, tmp_path):
    from potbot.api.openai_compat import OpenAICompatibility, parse_chat
    from potbot.controller import public_home_test_dispatch
    from potbot.controller.public_home_test_dispatch import ScopedPublicHomeDispatcher

    actor, grant, policy, _, scope = fixture()
    options = parse_chat(
        {
            "model": "potbot",
            "messages": [{"role": "user", "content": TASK}],
            "potbot_public_test_grant": str(grant),
            "max_tokens": 256,
        }
    )
    scope = replace(scope, task_sha256=hashlib.sha256(options["prompt"].encode()).hexdigest())
    consumed, calls, output = [], [], []

    def claim():
        if consumed:
            return False
        consumed.append(True)
        return True

    gateway = EvidenceGateway(
        (public_tool(),),
        public_test_scope=scope,
        public_test_current=lambda: True,
        public_test_claim=claim,
    )
    graph = ReasoningInvestigator(
        root=tmp_path, policy=policy, gateway_factory=lambda context, run, task: gateway
    )
    automatic = SimpleNamespace(
        directory=SimpleNamespace(policy=policy, database=object(), credentials=object()),
        evidence=object(),
        policy_path=tmp_path / "providers.json",
        _current=lambda: True,
    )

    class Directory:
        def __init__(self, db, p, credentials):
            assert p.allow_prompt_disclosure and not policy.allow_prompt_disclosure
            assert p.max_cost_microunits == 0
            self.catalog = lambda actor: pytest.fail("ordinary discovery")
            self.credentials = credentials

    class Selector:
        def __init__(self, *args, **kwargs):
            assert args[0] == scope and args[1] == policy

        def refresh(self):
            pass

        def select(self, role, query):
            return [route(NODE_SPECIALIZATION[role])]

    class Transport:
        def __init__(self, catalog, p, credentials, **kwargs):
            assert p.allow_prompt_disclosure and not policy.allow_prompt_disclosure

        def _invoke(self, candidate, system, prompt, opt, emit, run_id, cancelled):
            calls.append(candidate["roles"][0])
            assert candidate["model"] == MODEL
            if "'hypotheses'" in system:
                value = json.dumps(
                    {
                        "hypotheses": [
                            {
                                "hypothesis": "Check display URL",
                                "assumptions": [],
                                "questions": [
                                    {
                                        "channel": "external_tools",
                                        "query": "verify approved browser display URL",
                                    }
                                ],
                            }
                        ]
                    }
                )
            elif "'evaluations'" in system:
                value = _critique_for(prompt)
            else:
                value = "Approved public URL matched."
            emit(value)
            return value, {"prompt_tokens": 25, "completion_tokens": 15, "total_tokens": 40}, "stop"

    monkeypatch.setattr(public_home_test_dispatch, "HostedModelDirectory", Directory)
    monkeypatch.setattr(public_home_test_dispatch, "ScopedPublicHomeRoutes", Selector)
    monkeypatch.setattr(public_home_test_dispatch, "OpenAICompatibility", Transport)
    log = SimpleNamespace(emit=lambda *a, **k: None)
    dispatcher = ScopedPublicHomeDispatcher(automatic, graph, log)

    def never(*args, **kwargs):
        pytest.fail("ordinary routing must not handle scoped tests")

    api = OpenAICompatibility(never, policy, object(), public_home_dispatch=dispatcher)
    api.preflight(actor, options)
    assert not consumed and not calls
    result = api.stream(actor, options, output.append, uuid4().hex)
    assert result.text == "Approved public URL matched."
    assert output == [result.text] and result.invocations == 4
    assert calls == ["reasoning", "reasoning", "evaluation", "synthesis"]
    assert graph.gateway_factory is not None and not policy.allow_prompt_disclosure
    with pytest.raises(ScopeDeniedError):
        api.stream(actor, options, output.append, uuid4().hex)
    assert len(calls) == 4


def test_scoped_transport_requires_exact_model_stop_usage():
    from potbot.controller.public_home_test_dispatch import ExactScopedClient
    from potbot.models.providers import (
        ProviderCompleted,
        ProviderRequest,
        ProviderSelection,
        ProviderUsage,
    )

    request = ProviderRequest(ProviderSelection("gemini", MODEL, "gemini"), prompt="synthetic")
    usage = ProviderUsage(10, 5, 15)

    class Client:
        def __init__(self, terminal):
            self.terminal = terminal

        def stream(self, *a, **kw):
            yield self.terminal

    assert (
        list(
            ExactScopedClient(Client(ProviderCompleted("stop", usage, MODEL))).stream(
                request, uuid4()
            )
        )[-1].model
        == MODEL
    )
    for event in (
        ProviderCompleted("length", usage, MODEL),
        ProviderCompleted("stop", None, MODEL),
        ProviderCompleted("stop", usage, "unknown"),
    ):
        with pytest.raises(ScopeDeniedError):
            list(ExactScopedClient(Client(event)).stream(request, uuid4()))


def test_native_v2_grant_reader_requires_installed_exact_base(tmp_path):
    from potbot.controller.home_browser_evidence import HomeBrowserGrant, HomeBrowserGrantLoader

    actor, grant, policy, raw, scope = fixture()
    body = {
        "schema": "potbot-home-browser-grant/v2",
        "grant_id": str(grant),
        "workspace_id": str(actor.workspace_id),
        "principal_id": str(actor.principal_id),
        "agent_id": str(uuid4()),
        "session_id": "a" * 32,
        "lease_token": "private" * 7,
        "snapshot_id": str(uuid4()),
        "repository_state_id": str(uuid4()),
        "task_revision_id": str(uuid4()),
        "task_sha256": scope.task_sha256,
        "expected_display_url": "https://example.com/",
        "expected_title": "Example Domain",
        "expires_unix": scope.expires_unix,
        "navigation_receipt_sha256": "a" * 64,
        "public_test_scope": raw,
    }
    grant2 = HomeBrowserGrant.parse(json.dumps(body), actor)
    assert grant2.public_test_scope == scope and grant2.lease_token not in repr(grant2)
    path = tmp_path / "private" / "grant.json"
    path.parent.mkdir(mode=0o700)
    path.touch(mode=0o600)
    path.write_text(json.dumps(body))
    args = dict(
        path=path,
        actor=actor,
        database=None,
        artifacts=None,
        reasoning_root=tmp_path,
        service_token="s" * 48,
    )
    assert HomeBrowserGrantLoader(**args)._read() is None
    assert HomeBrowserGrantLoader(**args, public_test_policy=policy)._read() == grant2
    assert HomeBrowserGrantLoader(**args, public_test_policy=HostedPolicy())._read() is None


def test_deterministic_browser_observe_does_not_require_unused_model_research_role():
    actor, grant, _, raw, scope = fixture()
    exact = {**raw, "routes": [x for x in raw["routes"] if x["specialization"] != "research"]}
    grant_scope = PublicHomeTestScope.parse(
        exact, actor, grant, scope.task_sha256, scope.expires_unix
    )
    assert {r.specialization for r in grant_scope.routes} == {
        "reasoning",
        "evaluation",
        "synthesis",
    }
